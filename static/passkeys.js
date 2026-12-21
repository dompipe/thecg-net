// Passkey sign-in and account creation with the WebAuthn API.
// On Windows the browser opens Windows Hello (face, fingerprint or PIN).
// On Android it opens the screen lock or Google Password Manager; on iPhone
// Touch ID or Face ID. A security key works too.
(function () {
  "use strict";

  function b64uToBytes(text) {
    const clean = String(text || "").replace(/-/g, "+").replace(/_/g, "/");
    const pad = clean + "=".repeat((4 - (clean.length % 4)) % 4);
    const binary = atob(pad);
    const out = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i += 1) out[i] = binary.charCodeAt(i);
    return out;
  }

  function bytesToB64u(buffer) {
    const bytes = new Uint8Array(buffer || new ArrayBuffer(0));
    let binary = "";
    for (let i = 0; i < bytes.length; i += 1) binary += String.fromCharCode(bytes[i]);
    return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  }

  async function postJSON(url, body) {
    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "same-origin",
      body: JSON.stringify(body || {}),
    });
    let data = {};
    try { data = await res.json(); } catch (_) { /* non-JSON answer */ }
    if (!res.ok) {
      const error = new Error(data.error || "The passkey step failed. Try again.");
      error.data = data;
      error.status = res.status;
      throw error;
    }
    return data;
  }

  function supported() {
    return !!(window.PublicKeyCredential && navigator.credentials
      && typeof navigator.credentials.create === "function"
      && typeof navigator.credentials.get === "function");
  }

  function platformPrompt() {
    const ua = typeof navigator !== "undefined" ? String(navigator.userAgent || "") : "";
    if (/Android/i.test(ua)) return "Follow the screen lock or Google Password Manager prompt…";
    if (/iPhone|iPad|iPod|Macintosh/i.test(ua)) return "Follow the Touch ID or Face ID prompt…";
    if (/Windows/i.test(ua)) return "Follow the Windows Hello prompt…";
    return "Follow the passkey prompt…";
  }

  function describeFailure(err) {
    const name = err && err.name ? String(err.name) : "";
    if (name === "NotAllowedError" || name === "AbortError") {
      return "No passkey was used. Try again, or cancel and choose another way.";
    }
    if (name === "NotSupportedError" || name === "SecurityError") {
      return "This browser or page cannot use a passkey. Use the site address https://thecg.net and a current browser, or sign in with Google.";
    }
    if (name === "InvalidStateError") {
      return "This passkey is already on the account.";
    }
    return (err && err.message) || "The passkey step failed. Try again.";
  }

  function prepareCreation(options) {
    const publicKey = { ...options };
    publicKey.challenge = b64uToBytes(options.challenge);
    if (publicKey.user && options.user) {
      publicKey.user = { ...options.user, id: b64uToBytes(options.user.id) };
    }
    if (Array.isArray(options.excludeCredentials)) {
      publicKey.excludeCredentials = options.excludeCredentials.map((item) => ({
        ...item, id: b64uToBytes(item.id),
      }));
    }
    return publicKey;
  }

  function prepareRequest(options) {
    const publicKey = { ...options };
    publicKey.challenge = b64uToBytes(options.challenge);
    if (Array.isArray(options.allowCredentials)) {
      publicKey.allowCredentials = options.allowCredentials.map((item) => ({
        ...item, id: b64uToBytes(item.id),
      }));
    }
    return publicKey;
  }

  function creationAnswer(credential) {
    const response = credential.response || {};
    const transports = typeof response.getTransports === "function"
      ? response.getTransports() : [];
    return {
      credential: {
        id: credential.id,
        rawId: bytesToB64u(credential.rawId),
        type: credential.type || "public-key",
        response: {
          clientDataJSON: bytesToB64u(response.clientDataJSON),
          attestationObject: bytesToB64u(response.attestationObject),
          transports,
        },
        transports,
      },
      transports,
    };
  }

  function requestAnswer(credential) {
    const response = credential.response || {};
    const body = {
      id: credential.id,
      rawId: bytesToB64u(credential.rawId),
      type: credential.type || "public-key",
      response: {
        clientDataJSON: bytesToB64u(response.clientDataJSON),
        authenticatorData: bytesToB64u(response.authenticatorData),
        signature: bytesToB64u(response.signature),
      },
    };
    if (response.userHandle) body.response.userHandle = bytesToB64u(response.userHandle);
    return { credential: body };
  }

  async function createPasskey(mode, agree) {
    const options = await postJSON("/api/passkey/register/options", { mode, agree });
    const credential = await navigator.credentials.create({ publicKey: prepareCreation(options) });
    if (!credential) throw new Error("No passkey was made. Try again.");
    return postJSON("/api/passkey/register/finish", creationAnswer(credential));
  }

  async function signInWithPasskey() {
    const options = await postJSON("/api/passkey/login/options", {});
    const credential = await navigator.credentials.get({ publicKey: prepareRequest(options) });
    if (!credential) throw new Error("No passkey was used. Try again.");
    return postJSON("/api/passkey/login/finish", requestAnswer(credential));
  }

  function bind() {
    const loginBtn = document.querySelector("[data-passkey-login]");
    if (loginBtn) {
      const status = document.querySelector("#passkey-login-status");
      if (!supported()) {
        loginBtn.hidden = true;
        if (status) status.textContent = "This browser cannot use a passkey. Open the page in Chrome, or sign in with Google.";
      }
      loginBtn.addEventListener("click", async () => {
        loginBtn.disabled = true;
        if (status) status.textContent = platformPrompt();
        try {
          const out = await signInWithPasskey();
          window.location.assign(out.next || "/list");
        } catch (err) {
          if (status) status.textContent = describeFailure(err);
          loginBtn.disabled = false;
        }
      });
    }

    const createBtn = document.querySelector("[data-passkey-create]");
    if (createBtn) {
      const status = document.querySelector("#passkey-join-status");
      const box = document.querySelector("#join-agree-box");
      if (!supported()) {
        createBtn.hidden = true;
        if (status) status.textContent = "This browser cannot use a passkey. Join with Google instead.";
      }
      createBtn.addEventListener("click", async () => {
        if (box && !box.checked) {
          if (status) status.textContent = "Tick the box to agree to the Terms of use before you join.";
          box.focus();
          return;
        }
        createBtn.disabled = true;
        if (status) status.textContent = platformPrompt();
        try {
          const out = await createPasskey("new", 1);
          window.location.assign(out.next || "/list");
        } catch (err) {
          if (status) status.textContent = describeFailure(err);
          createBtn.disabled = false;
        }
      });
    }

    const addBtn = document.querySelector("#btn-passkey-add");
    if (addBtn) {
      const status = document.querySelector("#passkey-status");
      if (!supported()) {
        addBtn.hidden = true;
        if (status) status.textContent = "This browser cannot use a passkey.";
      }
      addBtn.addEventListener("click", async () => {
        addBtn.disabled = true;
        if (status) status.textContent = platformPrompt();
        try {
          const out = await createPasskey("add");
          if (status) status.textContent = "Passkey added.";
          window.location.reload();
          return out;
        } catch (err) {
          if (status) status.textContent = describeFailure(err);
          addBtn.disabled = false;
        }
      });
    }

    document.querySelectorAll("[data-passkey-remove]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const status = document.querySelector("#passkey-status");
        btn.disabled = true;
        try {
          await postJSON("/api/passkey/remove", { id: btn.getAttribute("data-passkey-remove") });
          window.location.reload();
        } catch (err) {
          if (status) status.textContent = describeFailure(err);
          btn.disabled = false;
        }
      });
    });

    const form = document.querySelector("#account-details-form");
    if (form) {
      const status = document.querySelector("#account-details-status");
      const button = form.querySelector("button[type=submit]");
      form.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        if (button) button.disabled = true;
        if (status) status.textContent = "Saving…";
        try {
          const out = await postJSON("/api/account/details", {
            name: (form.querySelector("#account-name") || {}).value || "",
            email: (form.querySelector("#account-email") || {}).value || "",
          });
          if (status) status.textContent = `Saved. Your account now uses ${out.email}.`;
          window.setTimeout(() => window.location.reload(), 800);
        } catch (err) {
          if (status) status.textContent = describeFailure(err);
          if (button) button.disabled = false;
        }
      });
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bind);
  } else {
    bind();
  }
})();
