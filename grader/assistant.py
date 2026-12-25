"""Tiny on-site assistant that answers questions from grader/site_guide.json.

The assistant is small and deterministic:
  1. Read the user prompt.
  2. Run the Lichtenstein pass: a LEXenstein-style lexical substitution that
     replaces prompt words with thesaurus concepts and links one hop to
     related concepts.
  3. Detect connector intent words (how, where, next, more, reset, problem).
  4. Score channels in listed order and keep the first best match
     (first come, first serve on ties).
  5. Render the channel's nested steps, exact route and links.
  6. Keep short conversation memory in the browser session so follow-ups such
     as next, more details or where does it go use the last channel.

No outside model or network service is called.
"""

from __future__ import annotations

import json
import re
import time
from functools import lru_cache
from pathlib import Path

GUIDE_PATH = Path(__file__).with_name("site_guide.json")
MAX_MESSAGE = 600
MAX_TURNS = 5
MIN_SCORE = 2.5
FOLLOW_SCORE = 8.0
STAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
PRONOUNS = frozenset({"it", "that", "this", "there", "them", "those", "one"})


@lru_cache(maxsize=1)
def guide() -> dict:
    """Load and cache the nested site guide JSON."""
    data = json.loads(GUIDE_PATH.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("site guide is not an object")
    return data


def _norm(value) -> str:
    return " ".join(str(value or "").lower().split())


def _words(text) -> list:
    return re.findall(r"[a-z0-9]+", str(text or "").lower())


def _phrase_in(text: str, phrase: str) -> bool:
    """True when phrase is a whole-word phrase in lowercase text."""
    phrase = _norm(phrase)
    if not phrase:
        return False
    pattern = r"(?<![a-z0-9])" + re.escape(phrase) + r"(?![a-z0-9])"
    return re.search(pattern, text) is not None


@lru_cache(maxsize=1)
def _index() -> tuple:
    """(guide data, phrase pairs, concept links, connector pairs, channels)."""
    data = guide()
    pairs = []
    connects = {}
    for entry in data.get("thesaurus") or []:
        if not isinstance(entry, dict):
            continue
        concept = _norm(entry.get("concept"))
        if not concept:
            continue
        links = []
        for related in entry.get("connects_to") or []:
            name = _norm(related)
            if name and name != concept and name not in links:
                links.append(name)
        connects[concept] = links
        seen = set()
        for phrase in [concept] + list(entry.get("words") or []) + list(entry.get("connectors") or []):
            text = _norm(phrase)
            if text and text not in seen:
                seen.add(text)
                pairs.append((text, concept))
    pairs.sort(key=lambda pair: (-len(pair[0]), pair[0]))
    connector_pairs = []
    for item in data.get("connectors") or []:
        if not isinstance(item, dict):
            continue
        intent = str(item.get("intent") or "").strip()
        if not intent:
            continue
        for phrase in item.get("phrases") or []:
            text = _norm(phrase)
            if text:
                connector_pairs.append((text, intent))
    channels = [row for row in (data.get("channels") or []) if isinstance(row, dict)]
    return data, pairs, connects, connector_pairs, channels


def lichtenstein_pass(raw: str) -> dict:
    """LEXenstein-style lexical substitution with one-hop concept links."""
    _data, pairs, connects, _connectors, _channels = _index()
    raw = _norm(raw)
    words = _words(raw)
    concepts = {}
    matched = []
    for phrase, concept in pairs:
        if _phrase_in(raw, phrase):
            if concept not in concepts:
                concepts[concept] = 3.0
            if phrase not in matched:
                matched.append(phrase)
    for concept in list(concepts.keys()):
        for related in connects.get(concept) or []:
            if related not in concepts:
                concepts[related] = 1.0
    return {"raw": raw, "words": words, "concepts": concepts,
            "matched": matched[:30]}


def analyze_prompt(message) -> dict:
    """Expand one prompt with thesaurus concepts and detect connector intents."""
    raw = _norm(message)
    if not raw:
        raise ValueError("empty question")
    expanded = lichtenstein_pass(raw)
    _data, _pairs, _connects, connectors, _channels = _index()
    found = []
    for order, (phrase, intent) in enumerate(connectors):
        if _phrase_in(raw, phrase):
            found.append((-len(phrase), order, intent))
    found.sort()
    intents = []
    for _negative_len, _order, intent in found:
        if intent not in intents:
            intents.append(intent)
    expanded["intents"] = intents
    return expanded


def _channel_score(channel: dict, analysis: dict) -> float:
    """Score one channel. The caller keeps the first channel with a higher score."""
    raw = analysis["raw"]
    words = set(analysis["words"])
    concepts = set(analysis["concepts"].keys())
    score = 0.0
    route = _norm(channel.get("route"))
    base_route = route.split("<")[0].rstrip("/")
    if base_route and base_route != "/" and base_route in raw:
        score += 12.0
    fields = [channel.get("channel"), channel.get("title")]
    fields += list(channel.get("aliases") or [])
    fields += list(channel.get("questions") or [])
    for field in fields:
        text = _norm(field)
        if text and _phrase_in(raw, text):
            score += 4.0 + min(4.0, float(len(text.split())))
    channel_id = _norm(channel.get("id"))
    if channel_id and channel_id in raw and _phrase_in(raw, channel_id):
        score += 5.0
    for keyword in channel.get("keywords") or []:
        word = _norm(keyword)
        if not word:
            continue
        if word in concepts:
            score += 3.0
        elif _phrase_in(raw, word) or word in words:
            score += 2.0
    for token in set(_words(channel.get("title", "") + " " + channel.get("channel", ""))):
        if len(token) > 2 and token in words:
            score += 0.5
    return score


def _has_pronoun(raw: str) -> bool:
    return bool(set(_words(raw)) & PRONOUNS)


def _parse_step_number(raw: str):
    match = re.search(r"\bstep\s+(\d{1,2})\b", raw)
    if not match:
        return None
    try:
        return int(match.group(1))
    except ValueError:
        return None


def _channel_by_id(channel_id: str, channels: list) -> dict | None:
    channel_id = str(channel_id or "")
    if not channel_id:
        return None
    for channel in channels:
        if channel.get("id") == channel_id:
            return channel
    return None


def _best_step_index(channel: dict, analysis: dict) -> int:
    """Best matching top-level step. Keep the first step on a tie."""
    steps = channel.get("steps") or []
    if not steps:
        return 0
    words = set(analysis["words"])
    concepts = set(analysis["concepts"].keys())
    best_index = 0
    best_score = 0.0
    for index, step in enumerate(steps):
        parts = [str(step.get("title") or ""), str(step.get("do") or "")]
        parts += [str(item) for item in (step.get("details") or [])]
        text = " ".join(parts).lower()
        tokens = set(_words(text))
        score = float(len(tokens & words))
        for concept in concepts:
            if concept in tokens or _phrase_in(text, concept):
                score += 1.5
        for sub in step.get("substeps") or []:
            if not isinstance(sub, dict):
                continue
            sub_parts = [str(sub.get("title") or ""), str(sub.get("do") or "")]
            sub_parts += [str(item) for item in (sub.get("details") or [])]
            sub_tokens = set(_words(" ".join(sub_parts)))
            score += 0.3 * float(len(sub_tokens & words))
        if score > best_score:
            best_score = score
            best_index = index
    return best_index


def _render_step(step: dict, lines: list, indent: int = 0) -> None:
    pad = "  " * indent
    label = str(step.get("step") or "").strip()
    title = str(step.get("title") or "Step").strip()
    if label.isdigit():
        lines.append("%s%s. %s" % (pad, label, title))
    elif label:
        lines.append("%s%s %s" % (pad, label, title))
    else:
        lines.append("%s- %s" % (pad, title))
    if step.get("do"):
        lines.append("%s   %s" % (pad, step.get("do")))
    for detail in step.get("details") or []:
        lines.append("%s   - %s" % (pad, detail))
    for link in step.get("links") or []:
        if isinstance(link, dict):
            what = link.get("what_to_do") or link.get("goes_to") or ""
            if what:
                lines.append("%s   - %s: %s" % (pad, link.get("text") or "Link", what))
            else:
                lines.append("%s   - %s" % (pad, link.get("text") or "Link"))
    for substep in step.get("substeps") or []:
        if isinstance(substep, dict):
            _render_step(substep, lines, indent + 1)


def _clean_memory(memory) -> dict:
    if not isinstance(memory, dict):
        memory = {}
    turns = []
    raw_turns = memory.get("turns")
    for item in raw_turns if isinstance(raw_turns, list) else []:
        if not isinstance(item, dict):
            continue
        question = str(item.get("q") or "")[:120]
        channel = str(item.get("channel") or "")[:40]
        if not question and not channel:
            continue
        try:
            step = max(0, int(item.get("step") or 0))
        except (TypeError, ValueError):
            step = 0
        turns.append({"q": question, "channel": channel, "step": step,
                      "at": str(item.get("at") or "")[:32]})
    try:
        last_step = max(0, int(memory.get("last_step") or 0))
    except (TypeError, ValueError):
        last_step = 0
    return {
        "last_channel": str(memory.get("last_channel") or "")[:40],
        "last_step": last_step,
        "last_question": str(memory.get("last_question") or "")[:160],
        "turns": turns[-MAX_TURNS:],
    }


def _safe_step_index(value, count: int) -> int:
    try:
        index = max(0, int(value or 0))
    except (TypeError, ValueError):
        index = 0
    if count <= 0:
        return 0
    return min(index, count - 1)


def _stamp() -> str:
    return time.strftime(STAMP_FORMAT, time.gmtime())


def _suggestions(channel: dict, data: dict, current: str) -> list:
    rows = []
    for question in channel.get("questions") or []:
        text = str(question or "").strip()
        if text and text.lower() != current.lower() and text not in rows:
            rows.append(text)
        if len(rows) >= 2:
            break
    for question in data.get("example_questions") or []:
        text = str(question or "").strip()
        if text and text.lower() != current.lower() and text not in rows:
            rows.append(text)
        if len(rows) >= 3:
            break
    return rows[:3]


BACKEND_LINKS = ("/paypal/", "/auth/", "/id-check", "/logout", "/api/",
                 "/cgstore/store/", "/moderation", "/mod-status", "/alerts")
ACTION_LINKS = ("/chat?with=", "/report?user=", "/report-transaction?order=",
                "/login?next=")


def _pressable_link(link) -> bool:
    """True for a normal site page the user can press. False for backend actions."""
    if not isinstance(link, dict):
        return False
    href = str(link.get("href") or "").strip()
    if not href:
        return False
    if href.startswith("#"):
        return True
    if not href.startswith("/"):
        return False
    if "<" in href or href.startswith(BACKEND_LINKS) or href.startswith(ACTION_LINKS):
        return False
    return True


def _links_for_response(channel: dict) -> list:
    rows = []
    for link in channel.get("links") or []:
        if not _pressable_link(link):
            continue
        rows.append({
            "text": str(link.get("text") or "Page"),
            "href": str(link.get("href") or ""),
            "goes_to": str(link.get("goes_to") or ""),
            "what_to_do": str(link.get("what_to_do") or ""),
            "why": str(link.get("why") or ""),
        })
    return rows


def _reply_for_channel(channel: dict, analysis: dict, *, used_memory: bool,
                       single_step: int | None, location_only: bool,
                       last_step_note: str = "") -> str:
    lines = []
    name = str(channel.get("channel") or channel.get("title") or "This page").strip()
    title = str(channel.get("title") or name).strip()
    heading = name if name.lower() == title.lower() else "%s: %s" % (name, title)
    if used_memory:
        lines.append("Picking up from the last topic.")
    if channel.get("where_it_goes"):
        lines.append("%s. %s" % (heading, str(channel.get("where_it_goes")).rstrip(".")))
    else:
        lines.append(heading + ".")
    if channel.get("why"):
        lines.append("Why it is here: " + str(channel.get("why")))
    if channel.get("who"):
        lines.append("Who can use it: " + str(channel.get("who")))
    if channel.get("cost"):
        lines.append("Cost: " + str(channel.get("cost")))
    steps = channel.get("steps") or []
    if location_only:
        if channel.get("purpose"):
            lines.append("What you can do there: " + str(channel.get("purpose")))
        step_titles = []
        for step in steps:
            if isinstance(step, dict) and step.get("title"):
                step_titles.append("%s. %s" % (step.get("step") or "", step.get("title")))
        if step_titles:
            lines.append("The steps on this page: " + "; ".join(step_titles))
    elif single_step is not None and steps:
        if last_step_note:
            lines.append(last_step_note)
        if 0 <= single_step < len(steps):
            lines.append("Here is step %d:" % (single_step + 1))
            _render_step(steps[single_step], lines, 0)
            next_index = single_step + 1
            if next_index < len(steps):
                next_title = str(steps[next_index].get("title") or "next step")
                lines.append("Next up: step %d - %s" % (next_index + 1, next_title))
            else:
                lines.append("That is the last step on this page.")
    else:
        lines.append("What you can do:")
        for step in steps:
            if isinstance(step, dict):
                _render_step(step, lines, 0)
    if "problem" in (analysis.get("intents") or []):
        tips = channel.get("if_something_goes_wrong") or []
        if tips:
            lines.append("If it does not work:")
            for tip in tips:
                lines.append("- " + str(tip))
    links = [link for link in (channel.get("links") or []) if _pressable_link(link)]
    if links:
        lines.append("You can also press:")
        ask_why = "why" in (analysis.get("intents") or [])
        for link in links:
            row = "- %s: %s" % (link.get("text") or "Page",
                                link.get("what_to_do") or link.get("goes_to") or "")
            row = row.rstrip(": ")
            if ask_why and link.get("why"):
                row += " Why: %s" % link.get("why")
            lines.append(row)
    return "\n".join(lines)


def _pack(reply: str, channel: dict | None, data: dict, memory: dict, *,
          used_memory: bool, focus_step: int | None, current: str) -> dict:
    return {
        "ok": True,
        "reply": reply,
        "channel": (channel or {}).get("id") or "",
        "channel_title": (channel or {}).get("title") or "",
        "route": (channel or {}).get("route") or "",
        "focus_step": (None if focus_step is None else focus_step + 1),
        "links": _links_for_response(channel) if channel else [],
        "memory_used": bool(used_memory),
        "suggestions": _suggestions(channel, data, current) if channel
                       else list(data.get("example_questions") or [])[:4],
        "memory": memory,
    }


def answer(message, memory=None) -> dict:
    """Answer one question from the guide with nested steps and short memory."""
    raw = " ".join(str(message or "").split())
    if not raw:
        raise ValueError("empty question")
    if len(raw) > MAX_MESSAGE:
        raw = raw[:MAX_MESSAGE]
    data, _pairs, _connects, _connectors, channels = _index()
    mem = _clean_memory(memory)
    analysis = analyze_prompt(raw)
    intents = analysis.get("intents") or []
    now = _stamp()

    if "reset" in intents:
        reply = ("Okay, starting fresh. Ask me anything about the site, like: "
                 "How do I grade a card?")
        cleared = {"last_channel": "", "last_step": 0, "last_question": "", "turns": []}
        return _pack(reply, None, data, cleared, used_memory=False, focus_step=None,
                     current=raw)

    # First come, first serve: strict > keeps the first channel on a tie.
    best_channel = None
    best_score = 0.0
    for channel in channels:
        score = _channel_score(channel, analysis)
        if score > best_score:
            best_score = score
            best_channel = channel

    last_channel = _channel_by_id(mem.get("last_channel"), channels)
    used_memory = False
    followed = False
    if last_channel:
        follow_intent = any(item in intents for item in
                            ("next_step", "previous_step", "more", "step_number"))
        if follow_intent and best_score < FOLLOW_SCORE:
            best_channel = last_channel
            used_memory = True
            followed = True
        elif ("location" in intents and _has_pronoun(raw)
              and best_score < FOLLOW_SCORE):
            best_channel = last_channel
            used_memory = True
            followed = True
        elif ((best_channel is None or best_score < MIN_SCORE)
              and (_has_pronoun(raw) or len(_words(raw)) <= 1)):
            best_channel = last_channel
            used_memory = True
            followed = True
    if best_channel is None or (not used_memory and best_score < MIN_SCORE):
        reply = ("I am not sure which page you mean yet. Try asking me something like:\n- "
                 + "\n- ".join(data.get("example_questions") or [])[:5])
        new_mem = dict(mem)
        new_mem["turns"] = (mem.get("turns") or []) + [{
            "q": raw[:120], "channel": "", "step": 0, "at": now}]
        new_mem["turns"] = new_mem["turns"][-MAX_TURNS:]
        return _pack(reply, None, data, new_mem, used_memory=False,
                     focus_step=None, current=raw)

    channel = best_channel
    steps = channel.get("steps") or []
    same_as_memory = bool(last_channel and channel.get("id") == last_channel.get("id"))
    step_number = _parse_step_number(raw)
    single_step = None
    location_only = ("location" in intents and used_memory and _has_pronoun(raw))
    step_note = ""
    focus = 0
    if same_as_memory and used_memory:
        mem_step = _safe_step_index(mem.get("last_step"), len(steps))
        if "step_number" in intents and step_number is not None:
            single_step = _safe_step_index(step_number - 1, len(steps))
            focus = single_step
        elif "next_step" in intents:
            if mem_step >= len(steps) - 1:
                single_step = mem_step
                step_note = "That is the last step on this page."
            else:
                single_step = min(len(steps) - 1, mem_step + 1)
                focus = single_step
        elif "previous_step" in intents:
            single_step = max(0, mem_step - 1)
            focus = single_step
    elif step_number is not None and "step_number" in intents and not location_only:
        single_step = _safe_step_index(step_number - 1, len(steps))
        focus = single_step

    if single_step is not None:
        focus = single_step
    reply = _reply_for_channel(channel, analysis, used_memory=used_memory,
                               single_step=single_step, location_only=location_only,
                               last_step_note=step_note)

    turns = list(mem.get("turns") or [])
    turns.append({"q": raw[:120], "channel": str(channel.get("id") or ""),
                  "step": int(focus) + 1 if steps else 0, "at": now})
    new_mem = {
        "last_channel": str(channel.get("id") or ""),
        "last_step": int(focus) if steps else 0,
        "last_question": raw[:160],
        "turns": turns[-MAX_TURNS:],
    }
    result = _pack(reply, channel, data, new_mem, used_memory=used_memory,
                   focus_step=(single_step if single_step is not None else None),
                   current=raw)
    # Follow-up answers already point at the chosen step; include it for callers.
    if single_step is not None:
        result["focus_step"] = single_step + 1
    return result


def channel_count() -> int:
    """Number of channels in the guide."""
    return len(guide().get("channels") or [])
