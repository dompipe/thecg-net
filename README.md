# TCG Card Grader

A web app for trading cards. Upload or photograph a card, confirm the outline,
place the centering frame, and get a report for centering, corners, edges and
surface on the front and back. It supports Pokémon, Magic: The Gathering, One
Piece and sports cards, with BGS-style or PSA-style reports.

The app also includes sign-in with Google or a passkey, daily free grading time
and a paid month pass,
store banners, trade listings and chat, card search, The CG Store (a card shop)
with a cart, PSA slab lookup, PayPal pass and card-sale payments, and a $2
submission worksheet that makes a filled PSA or BGS PDF (clearly labelled as a
worksheet, not the official form).

## Requirements

- Python 3.10 or newer
- Packages in `requirements.txt`:
  - Flask 3
  - numpy
  - Pillow
  - `webauthn` (passkeys)

## Run locally

```bash
python -m venv .venv
.venv/Scripts/activate        # Windows; use source .venv/bin/activate on Linux/macOS
pip install -r requirements.txt
python app.py                 # http://127.0.0.1:5000
```

Optional settings can live in `deploy/site.env` or beside `app.py` as
`site.env` (copy `deploy/site.env.example`). On a server, `passenger_wsgi.py` is
the WSGI entry point for cPanel/Passenger.

## How grading works

Every measurement runs on the rectified card: the detected corners are warped
to a fixed 1080 x 1512 pixel frame (standard 2.5 x 3.5 in / 63.5 x 88.9 mm
card, aspect 1.4). Results are independent of photo angle and distance.

| Area | Measurement |
| --- | --- |
| Centering | The four inner-frame lines give left/right and top/bottom border widths, the split in percent, and deviation from 50:50. The rounded card corners are excluded. An askew inner border (one border line tilted so the side is wider at one end than the other) is measured per side and reported as a centering issue. |
| Corners | The corner shape is measured from the photo: three or more matching background arcs (even a 1 px arc run) mean rounded corners, and no arcs means square corners. When no arc shows, the shape is uncertain (a tight crop or a border close to the mat colour can hide it), so the usual shape for the game is the fallback: rounded for TCG cards, square for sports cards. The result also reports `corner_shape_source` as `photo` or `fallback`. A tight card scan (the picture is the card, with no surrounding mat) uses the picture frame as the card edge, so the outline does not lock onto the inner printed frame and crop the real corners away. Each corner is then scored on its own: colour wear, whitening against that corner's local border, extra rounding or blunting versus the card's other corners, frayed cut texture, a ding at the tip, and a straight-fold search that ignores printed pattern edges. Designed round-corner fill on a scan is not whitening. The analysis returns `corner_views`: a zoomed crop and a flaw overlay for each corner. |
| Edges | The same wear tests along each edge band, excluding corner patches. Printed patterns, keylines and large even-color border blocks are treated as design, not wear. Small, sharp pits on the border edge are counted as wear even when they are too short or too small for the run and patch rules; each pit adds severity to that edge. A bright white tip that starts on the inner border line (within 2 px) and points into the picture is edge wear, not surface wear, when 3 or more tips show together on the same edge, and only on photos with enough resolution for 16× zoom (not the 10× grading base). Tips that point into the border band do not count. Tip groups lower the edge subgrade in fixed steps: 3 tips take 0.5 point, 4 or more tips take 1 point, and each full group of 3 tips above 4 takes another 0.5 point. |
| Surface | Scratches, creases, fish eyes, specks and wear patches on the printed area, inside the frame lines. A fish eye is a small dark round print defect inside a light halo on quiet print. Scuffs that start five or more pixels inside a guide line are counted and named as surface wear, not edge or corner wear. Faded print is ink that lost density: a large pale patch of one ink, much lighter and paler than the full ink and joined to it across a soft edge. A pale printed colour field that meets full ink of the same hue across a crisp printed edge is design, not faded print. |

### Centering standards

Centering uses the published tables in `grader/standards.py`:

- **PSA-style** (front limit): 10 = 55/45, 9 = 60/40, 8 = 65/35, 7 = 70/30,
  6 = 80/20, 5 and 4 = 85/15, 3 and 2 = 90/10, 1 = no limit. Back limits: 10 =
  75/25, all lower grades = 90/10.
- **BGS-style** (front limit): 10 = 52/48, 9.5 and 9 = 55/45, 8 = 60/40,
  7 = 65/35, 6 = 70/30, 5 = 75/25, 4 = 80/20, 3 = 85/15, 2 = 90/10, 1 = no
  limit. Back limits: 10 = 55/45, 9.5 = 60/40, 9 = 70/30, 8 = 80/20,
  7 = 90/10, 6 and 5 = 95/5, 4 and below = no limit.

A ratio of 55/45 is 5 points off 50:50. The worse axis and worse side decide
the grade. Beckett's table prints 50/50 for a Pristine front, but measured BGS
centering 10 slabs sit at 52/48 or better, so the BGS front 10 row uses 52/48
(2 points off centre). It is the only published ratio widened here.

A BGS card with four 10 subgrades shows **Black Label**. A card with three 10
subgrades and one 9.5 shows **Pristine** (the gold label). Both use the same 10
centering tolerance, 52/48 front and 55/45 back. A Pristine card gets a BGS
overall grade of 10; otherwise the BGS-style overall grade is a weighted mean
(centering 4, corners 3, edges 2, surface 1), rounded down to the half point and
capped at 0.5 above the worst subgrade. PSA-style follows the lowest subgrade.
Saved cards, trade cards, the dashboard and the card page show the BGS label
and mark grades as estimates. One save keeps both graded sides, so the back side shows in My list,
trade, search, the dashboard and card details. The detail page also shows the
saved other side photo while that side is visible. Every overall grade says
estimate. The grader shows a small thumbnail carousel of the loaded front and
back pictures; a click on a thumbnail or arrow turns the card over in a loop.
Show More on My list, Trade and Search shows the real saved card pictures and a
click opens them full page, with arrows that turn the card over.

Wear severity (0 = pristine, 100 = severe) maps to subgrades with
`SEVERITY_BANDS` in `grader/scales.py` (10 at 1.0, 9.5 at 2.0, 9 at 3.5, down to
1 at 100).

An optional calibration profile (`calibration.json`, or the path in
`CARDER_CALIBRATION`) can override the wear and centering bands from graded
sample photos.

### Printed border catalog

`borders.csv` (or the path in `CARDER_BORDERS`) lists printed border widths in
percent per game/set/card number and side, with `*` wildcards for sets. The catalog supplies the fixed printed width; the photo supplies the cut's split.
The two are fitted into a centering frame, and a large difference from the
listed width is reported as a warning.

### Card border, data and Sports Card Pro check

The My list card form calls `POST /api/card/border/<id>` to read the saved photo
border and keeps a known result in `data/border_id/known.json` for later checks.
`POST /api/card/number` fills the card from kept border ids and checklists when
the year or maker is missing it uses the entered card name and number. **Check
card** (`POST /api/card/details/<id>` with `"check": true`) saves all card
details, remembers the border result, then runs the price check and returns the
result to the form. Groq browser search is the only reader of Sports Card Pro.
The site makes no direct Sports Card Pro request. When `GROQ_API_KEY` is set,
Groq uses browser search to read the card value for its grade from the Sports
Card Pro card page. Without the key, no price is read.

## API


Pages return HTML. API routes return JSON unless noted:

- `GET /api/health` - build id and readiness.
- `POST /api/analyze` - analyze a photo or data URL; returns outline, frame,
  metrics and findings.
- `POST /api/grade` - grade from measured sides using a scale and profile.
- `GET /api/quota`, `POST /api/usage/time` - daily grading time and pass status.
- `GET /api/photos`, `GET /my-photo/<filename>`, `GET /trade/photo/...` - photos.
- `GET /api/trade/card/<owner key>/<card id>` - grader fields, guide and photo URL of one
  visible for-sale card and its saved other side, for the **Put in grader** button on Trade,
  Search and the card page.
- `GET/POST /api/list`, `DELETE /api/list/<id>`, `DELETE /api/card/photo/<id>`,
  `DELETE /api/photo/<filename>`, `GET /api/slab-lookup`, `GET /api/users`, `GET /api/chat/<key>`.
  My list has card check boxes with action buttons to put cards for sale or take them
  off sale, plus Delete picture controls for card pictures and saved pictures not on a card.
- `POST /api/card/details/<id>`, `POST /api/sell/<id>`, `POST /api/card/sold/<id>`,
  `POST /api/profile/paypal`, `POST /api/profile/contact`.
- PayPal: `GET /paypal/pass`, `GET /paypal/trial`, `GET /paypal/seller`, `GET /paypal/store/<token>`,
  `GET /paypal/seat/<key>`, `GET /pay/<owner_key>/<id>`, `GET /paypal/return`,
  `GET /paypal/cancel`.
- Pages: `/`, `/card`, `/trade`, `/search`, `/cgstore` (old `/shopify` and `/shop`
  paths redirect to `/cgstore`), `/cgstore/card/<owner key>/<card id>` (old
  address; redirects to `/trade/card/<owner key>/<card id>`),
  `/cgstore/checkout?item=<owner key>:<card id>`,
  `/forms`, `/forms/sample.pdf?grader=PSA` (or `BGS`), `/forms/<token>`,
  `/forms/<token>/pdf`, `/forms/<token>/print`,
  `/slab-lookup`, `/store`,
  `/banner/<token>`, `/join`, `/login`, `/dashboard`, `/list`, `/pay`,
  `/analytics`, `/users`, `/guide`, `/privacy`, `/terms`,
  `/shipping-returns`, `/buyer-protection`, `/seller-protection`.
- The Shopify section shows cards for sale with search, game filter, sort, product
  pages with front and back pictures, and a browser cart. Every visitor can see
  the cards, pictures and prices. Only signed-in site members (accounts that
  agreed to the Terms) with an active $10 a month pass can buy from The CG Store
  section. It is the same pass that covers selling on Trade and grading. Visitors see "Sign in to buy" and "Join to buy" links in place of Add
  to cart and PayPal Wallet controls. Signed-in members without the pass see a
  pass note and a "Pay $10 for 30 days" link in place of the buy controls. The
  checkout page sends signed-out people to sign-in, so a purchase needs a site
  account.
- The Shopify checkout needs an active $10 a month membership pass (30 days).
  Signed-in members without the pass can open the checkout, but it shows a pass
  gate and no pay links. The gate starts `/paypal/pass?next=cgstore`, and a paid
  pass returns to `/cgstore?pay=pass`. The cart's PayPal Wallet button opens the
  checkout page. With card payments active, PayPal Wallet pays through
  `/pay/card/<owner key>/<card id>`. While card payments are off, a paid member
  sees the seller's PayPal email, link and QR code for a direct PayPal Goods and
  Services payment. Paid members see the "CG Store" link to the
  external CG Store shop at https://thecardgrader.myshopify.com/; that external
  shop needs its own access settings to block non-members. The same page also
  shows the products of the CG Store below the card shop, read
  with the Shopify Storefront API (`grader/shopify_store.py`) when
  `SHOPIFY_STOREFRONT_TOKEN` is set.   Every visitor sees the products, prices
  and pictures. All store links stay off until the account has joined and has
  an active $10 pass: only then do the product links and the Buy button (which
  opens Shopify checkout, where Shop Pay is available) show. Other viewers see
  plain text instead of links. Every product image is pre-downloaded on the
  server (`tools/shopify_images.py`, saved in `data/shopify_images`) and served
  from `/cgstore/img/<name>`; a picture that is not saved yet still uses the
  Shopify CDN address. The tool keeps saved images and only fetches missing
  ones, unless `--refresh` is given. Run it from cron to pick up new pictures.
- Buying on thecg.net Trade and card pages is free for signed-in members: no
  $10 pass is needed. They see the seller's email, other contact info and, while
  card payments are off, the seller's PayPal email and payment QR code. Signed-out
  visitors see the cards and prices and a sign-in link, but contact details stay
  hidden. `/pay/card/<owner key>/<card id>` needs only a signed-in joined member.
  Trade and search buy buttons show only to members. The $10 pass is still for
  grading and selling, and the same pass lets a member buy in the Shopify shop
  (there is no separate selling pass; without it, a pass popup asks to pay when
  a card is listed).
- The `/forms` page is a five-step wizard (grader, details, service, cards,
  review and pay) that makes a PSA or BGS submission worksheet for $2. Before
  payment, the page states that it is not an official PSA or BGS form: BGS
  accepts only its official form, and PSA card submissions are made online. It
  also links to free sample PDFs (`/forms/sample.pdf?grader=PSA` and `?grader=BGS`)
  that are marked SAMPLE and open without sign-in or payment. A signed-in user
  enters contact details, the service level and up to 25 card lines. PayPal takes
  the one-time $2 payment (order purpose `form_fill`). After capture,
  `/forms/<token>` offers the filled worksheet PDF to download and a print view.
  The PDF is a prepared worksheet from thecg.net, not an official PSA or BGS form.
  Unpaid drafts older than two days are removed automatically.
- Auth: `/auth/google`, `/auth/google/callback`, `/logout`, and
  `/api/passkey/{register,login}/{options,finish}`, `/api/passkey/remove`.

## Configuration

Settings are read from the environment or `site.env`. Common names:

- Site: `CARDER_SITE`, `CARDER_SITE_URL`, `CARDER_CONTACT`, `CARDER_OWNER`,
  `CARDER_LAW`, `CARDER_HTTPS`, `CARDER_SETUP`.
- Sign-in: `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REDIRECT_URI`,
  `CARDER_SECRET`, `PASSKEY_ORIGIN`, `PASSKEY_RP_ID`.
- Card prices: `GROQ_API_KEY` (server-only key for Groq; Groq browser search
  is the only reader of Sports Card Pro and reads card and wanted prices when
  set), `GROQ_MODEL` (default `openai/gpt-oss-120b`). Without a Groq key,
  prices are not updated. `GROQ_VISION_MODEL` (default `qwen/qwen3.8-27b`) lets
  Groq look at a logged-in member's saved card picture and read its player or
  character, year, maker, sport, card number and Black Label or Pristine slab
  label mark from the Card info form on My list.
- Card photos and picture search: `CARDER_PHOTO_CACHE`, `GOOGLE_API_KEY`,
  `GOOGLE_CSE_ID`, `BRAVE_SEARCH_API_KEY`, `GROQ_API_KEY`. Picture search asks
  Google first, then Brave, then Groq. With only a Groq key, Groq browser search
  finds direct card picture links for the daily ten-card check.
- Payments: `CARDER_PAY_URL`, `CARDER_PAYPAL_CLIENT_ID`,
  `CARDER_PAYPAL_CLIENT_SECRET` (or `PAYPAL_CLIENT_ID` /
  `PAYPAL_CLIENT_SECRET`), `PAYPAL_ENV` (`sandbox` for testing), `PAYPAL_API_BASE`,
  `PAYPAL_PARTNER_BN_CODE`, `PAYPAL_PARTNER_MERCHANT_ID`, `PAYPAL_ESCROW`,
  `PAYPAL_BUYER_PROTECTION_URL`, `PAYPAL_SELLER_PROTECTION_URL`. PayPal checkout
  takes a PayPal account or a credit or debit card when PayPal offers it. Card
  sales pay the seller's PayPal account directly once the client id and secret
  are set. A partner BN code is optional and sent for attribution when present.
  `PAYPAL_ESCROW=1` asks for delayed disbursement; it is off by default. With
  held funds, the seller marks the card shipped, the site waits 3 days, then
  releases the money to the seller with PayPal Referenced Payouts. A buyer
  problem report holds the release. The seller can refund the buyer through
  PayPal from the sold-card page; a refund stops the release. The hourly cron
  `deploy/thecg-release-sales.cron` runs `tools/release_sales.py`; the dashboard
  and sold-card page also check due releases. Seller PayPal onboarding uses
  Partner Referrals from `/seller/paypal/connect` and checks the merchant
  integration record before held card payments start. The integration needs
  `PAYPAL_PARTNER_MERCHANT_ID`; a return saves the merchant ID and verifies
  payments receivable, confirmed email and the PAYMENT, REFUND and
  DELAY_FUNDS_DISBURSEMENT permissions. PayPal debug IDs are logged to
  `data/paypal_debug.log` and saved on sale records. An `INSTRUMENT_DECLINED`
  capture sends the buyer back to the card page to choose another payment
  method instead of retrying the same capture. Card orders send one physical-good
  line item and the buyer's PayPal shipping address. Pass, trial, worksheet,
  featured and seat orders send a digital-good line item with no shipping.
  Card fields (`paypal.CardFields`) let eligible buyers enter card and billing
  details on the pay, card detail and CG Store checkout pages. PayPal hosts the
  card inputs in iframes; the site never receives card numbers. They show only
  when PayPal says the buyer is eligible. The card fields use the same order API
  and `/paypal/return` capture flow as the PayPal buttons.
- PSA slab lookup: `PSA_API_TOKEN`, `PSA_API_BASE`.
- Shopify Storefront API: `SHOPIFY_STOREFRONT_TOKEN` (server-only),
  `SHOPIFY_STORE_DOMAIN` (default `thecardgrader.myshopify.com`),
  `SHOPIFY_API_VERSION` (default `2026-07`).
- Shopify Admin API read-only access for the CG Store item costs:
  `SHOPIFY_ADMIN_TOKEN` (custom app token), or `SHOPIFY_ADMIN_CLIENT_ID` and
  `SHOPIFY_ADMIN_CLIENT_SECRET` (client credentials grant). The app needs the
  `read_products` and `read_inventory` scopes. Server-only; never in a page,
  `carder.zip` or a commit. When set, each CG Store item shows its discount
  percent and current tracked stock count. Original price is cost per item divided by
  (1 - supplier margin percent). Supplier margins are BTCTC 30%, Hall of Fame
  Sports Memorabilia 25%, Pokemon Trainer Jake 5%, and Trading Card World 5%.
  Discount percent is (original price - current price) / original price x 100.
  Margin percent is (current price - cost per item) / current price x 100.
- eBay sheet tool: `EBAY_CLIENT_ID`, `EBAY_CLIENT_SECRET`.
- Paths: `CARDER_DATA` (data root, default `data`), `CARDER_CACHE`,
  `CARDER_BORDERS`, `CARDER_CALIBRATION`, `CARDER_MARKET_CACHE`.
- Debug: `CARDER_BORDER_DEBUG`, `CARDER_DAMAGE_DEBUG`.

Never put secrets (`site.env`, API tokens, keys) in a public archive or page.
Dummy values for `PAYPAL_CLIENT_ID`, `PAYPAL_CLIENT_SECRET` and `PSA_API_TOKEN`
let configuration-dependent tests run without real keys.

## Data and accounts

Data is stored as small files under `CARDER_DATA` (default `data/`):
accounts, agreements, lists, pictures, usage, sellers, stores, orders, sales,
chat, analytics, presence and paid or pending form fills. Each signed-in account
gets 4 free cards per Detroit day (1 free card plus 3 more for signing in) and each visitor gets 1 (one card is one photo; the same
photo sent again does not use another free card). A visitor who is not signed in
opens the grader with the BGS 10 Kareem Abdul-Jabbar sticker sample
(`static/sample-kareem-abdul-jabbar-sticker.webp`) in Adjust outline mode; that
exact photo never uses or needs the free card. Then a $10 pass gives 30 days
of unlimited grading and selling (one active pass per account; buying again
extends it). A signed-in new account can take one trial: $1 for 7 days
(`/paypal/trial`); the account usage record marks it as a paid $1 trial
(`trial_paid`) and marks it used (`trial_used`) so the account cannot take it
again. Without PayPal set up, the owner adds it by hand with
`tools/add_pass.py --trial --email user@example.com` after the $1 payment. Accounts in
`UNLIMITED_EMAILS` in `grader/usage.py` have no limit.

## Tools

- `tools/build_zip.py` - build the deployment archive `carder.zip` (code and
  static files only).
- `tools/calibrate.py` - fit a calibration profile from labelled slab photos.
- `tools/daily_tens.py` - daily card discovery/calibration job.
- `tools/border_check.py`, `border_truth.py`, `wear_probe.py` - border and wear
  diagnostics.
- `tools/corner_probe.py` - print per-corner scores and write zoomed corner
  crops with flaw overlays.
- `tools/add_pass.py`, `mark_seller_paid.py` - manual account helpers.
- `tools/release_sales.py` - release held card-sale money after the 3-day wait.
- `tools/ebay_sheet.py` - build an eBay listing sheet.
- `tools/cutout.py`, `google_link.py`, `daily_task.py` - utility scripts.

## Tests

```bash
python -m unittest discover -s tests -t .
```

The suite covers grading math, image measurements, API routes, accounts, trade,
store banners, passkeys and integrations (external calls are mocked). Some tests
expect optional settings; set placeholder values if no `site.env` is present:

```bash
PAYPAL_CLIENT_ID=test PAYPAL_CLIENT_SECRET=test \
PSA_API_TOKEN=test CARDSIGHT_API_KEY=test \
python -m unittest discover -s tests -t .
```

This project is an independent measurement aid and is not affiliated with PSA,
Beckett (BGS), CGC or any grading company. Grades are estimates from photos.
