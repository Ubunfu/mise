# Mise

Pantry quantities for [Mealie](https://mealie.io). Mealie stays the source of truth for recipes,
foods, units and the shopping list; Mise adds how much of each food you actually have.

- **Stock.** Count the 20–30 foods that matter (flour, eggs, rice) in grams, millilitres or
  pieces. Everything else is simply *have* or *out*. Staples (salt, oil, spices) are always
  counted as on hand and never nag you.
- **Enough or short, per recipe.** Each ingredient shows have / need / short, scaled to the
  servings you pick: “Flour: have 2.4 c, need 3 c, short 0.6 c”. Ingredients not linked to a
  Mealie food are marked *can't check* instead of guessed.
- **Shortfall to the shopping list.** On a recipe in Mise's Recipes tab, *Add N to shopping
  list* (shown only when something is short or out) adds only what's missing to your Mealie list,
  rounded up to what you'd buy (0.6 c flour becomes one 2 lb bag). Mealie merges it into an
  existing line for the same food instead of adding a duplicate.
- **One food at a time.** The cart button on any pantry row (or *Add 1 box to shopping list*
  in a food's sheet) puts that food on the list: counted foods as one of their usual size,
  have/don't foods and staples with no amount. On a recipe, each ingredient's cart button adds
  the amount the recipe calls for at the servings shown, even if you have it. Both use the same
  list as the shortfall button, and Mise never trims what you add this way.
  A cart turns green with a check when that food is already on any of the household's Mealie
  lists (unchecked, however it got there); tapping it says what's there and offers *Add more*.
- **Mealie's own button works too.** Add a recipe with *Add to shopping list* in Mealie, from
  anyone's account, and within a minute Mise takes off what you have enough of and cuts what
  you're short on to the shortfall. Only what a recipe newly adds is checked, so anything you
  put back by hand stays. When one food lands on the list more than once in different units
  (1 cup of sugar for a cake, 2 tbsp for its topping), Mise adds them up, checks the total, and
  leaves a single line with what you're short. If one of them is in a unit Mise can't convert
  for that food (say a recipe wants a *can* of sugar and sugar has no can size), Mise can't know
  how much to buy, so it says so loudly: the line in Mealie gets a “⚠ Mise can't convert can for
  Sugar” note, Mise's Pantry shows a banner with *Fix units*, and Home Assistant gets a
  `unit_problem` event (see the example automation below). That food's lines stay as Mealie added
  them until you add the unit; then the warning comes off and they're trimmed within a minute. Shopping lists belong to the whole Mealie household, but Mealie only
  shows the lists the signed-in person created until you tick *Show all* on its Shopping Lists
  page (once per browser).
- **Cooking takes it out.** Tap *I Made This* in Mealie (or *We made this* in Mise) and the
  recipe's counted ingredients come out of stock right away. The Pantry screen shows what was
  taken, with Undo. Have/out foods (a jar of cumin) aren't used up by one recipe, and staples
  are never counted.
- **Shopping puts it back.** Items you check off on Mealie's shopping list land in a put-away
  tray with a suggested amount (the item's own quantity, or that many of the food's usual size). Confirm or fix
  them on the Put away screen; anything left for a day goes in with the suggestion.
- **Barcodes.** Tap *Scan* and photograph a barcode (or type its number). Mise looks the product
  up on [Open Food Facts](https://world.openfoodfacts.org), asks once which Mealie food it is and
  how much is in it (“454 g”, “4” sticks, “1 box”), and remembers it as one of the sizes you buy
  that food in. After that the same
  barcode goes straight into stock. Scanning on the Put away screen fills in what you actually bought.
- **Home Assistant.** Over MQTT, Mise shows up in Home Assistant as a device with *Low or out*,
  *To put away*, *Expiring soon* and *Shopping list* sensors (each a count, with the items listed),
  an Activity event for notifications (with Undo from the notification), and Undo / Sync buttons.
- **Grouped by food type.** The pantry is split into collapsible sections (Baking, Grains & pasta,
  Canned & jarred, Spices, Dairy & eggs, Produce…). Mise guesses each food's type from its name
  (garlic is Produce, garlic powder is Spices); pick another, or make up your own, on the food's
  screen. A *Low / Out* section stays pinned on top, and search opens every section. Store aisles
  stay in Mealie's food labels.
- **Keep stocked, or only when a recipe needs it.** Each food is *Keep stocked* to start with.
  Foods you only buy for one recipe (saffron, fish sauce) can be set to *Only when a recipe needs
  it*, on the food's screen or with the bell button on its Low / Out row. They leave Low / Out
  and Home Assistant's low-or-out sensor and sit quietly in their type at zero, but recipes that
  need them still show them as short and can put them on the shopping list.
- **New, renamed and removed foods.** When Mealie has no food by the name you type, on the scan
  screen or in the pantry search, *Create* adds it to Mealie's foods. On a food's screen,
  *Rename or change food* moves its stock, units and barcodes to another Mealie food (made new
  if needed), and *Remove from pantry* clears it from Mise. Neither renames nor deletes the
  Mealie food itself, since recipes may use it.
- **Activity and undo.** Every change records who made it. Undo works even after later changes.

Phone-first web app: add it to your home screen from the browser. No app store.

## How it fits together

```
phone (PWA) ──► Mise :9925 ──► Mealie API (/api)
                   │
                   └── SQLite: /data/mise.db
```

- Each person signs in with **their own Mealie API token** (Mealie → profile → *API Tokens*).
  Mise checks it against Mealie, acts as that person in Mealie, and shows their name in Activity.
- `MEALIE_TOKEN` is Mise's own token, for background work: once a minute Mise checks Mealie for
  new “I Made This” entries and checked-off shopping items. Without it, nothing updates
  automatically. Only entries and check-offs made after Mise starts watching count, so old
  history is never deducted.
- Foods and units are always Mealie's IDs, so names never drift apart.
- For foods Mise doesn't track yet, the recipe check falls back to Mealie's own on-hand flag.

### Units: how it's bought, counted and cooked with

Each counted food has its own short list of units, each one defined by another unit you know,
never by grams you'd have to look up. Butter, for example:

| Role | Butter |
| --- | --- |
| **You buy it as** (one or more; the dotted one is the usual size) | 1 box = 4 sticks |
| **Keep count in** (exactly one) | stick, defined as 1 stick = ½ cup |
| **Recipes use** | stick, cup, tablespoon (the last two need nothing: Mise knows 16 tbsp to a cup) |

Mise follows the chain (box → stick → cup → tbsp), so stock shows as “6.5 sticks”, a recipe's
“4 tbsp” takes half a stick, and a shortfall goes on the shopping list as whole boxes. A bare
number you type means the count unit (“3” is three sticks); “2 boxes”, “1 1/2 cups” and “500 g”
work too.

- **Starter set.** Common foods (butter, eggs, flour, sugar, milk, onions, garlic…) come set up
  with US units. A food set up before this shows a *Use the usual setup?* button instead of
  changing on its own.
- **Recipes teach it.** Every recipe Mise checks records which units it uses for each food. The
  food's *Recipes use* section lists them, and asks “1 pat = ?” for any it can't convert yet.
- **Grams in the background.** Underneath, stock is kept in grams, millilitres or pieces, picked
  from the count unit, so changing the count unit never changes how much you have. Grams per
  cup and grams per piece (pre-filled for common foods, under *Weight*) are only needed to link
  a barcode's “454 g” to sticks.
- Containers in recipes (“1 can”, “a bag”) mean the food's unit of that name, else its usual size.

## Run it on TrueNAS SCALE

1. In Mealie, create an API token for Mise (a dedicated “mise” user is tidiest, any user works).
2. Create a dataset for Mise's database, e.g. `tank/apps/mise`, and give it to the `apps` user
   (ID 568), which Mise runs as. In System → Shell:
   `sudo mkdir -p /mnt/tank/apps/mise && sudo chown -R 568:568 /mnt/tank/apps/mise`.
   Without this, the app restarts over and over and its log says it can't write its database.
3. Apps → Discover Apps → ⋮ → **Install via YAML**, paste [`deploy/truenas-compose.yaml`](deploy/truenas-compose.yaml)
   and fill in the `CHANGE ME` values. Its `x-portals` block gives the app TrueNAS's **Web UI**
   button. TrueNAS reads that block only when the app is installed, so if you add it to an app
   that's already installed, delete the app and install it again (your data stays in the dataset).
4. The image is published privately to `ghcr.io/ubunfu/mise` by CI on every merge to `main`.
   Because the repository is private, add a registry login on TrueNAS
   (Apps → Configuration → Docker Registries: `ghcr.io`, your GitHub username, and a
   [personal access token](https://github.com/settings/tokens) with only `read:packages`).
5. Open `http://<truenas>:9925` (or its Tailscale name) on your phone, sign in, and
   *Add to Home Screen*.

Back up `mise.db` with the same job that backs up Mealie.

If the app keeps restarting, read its log from System → Shell, which still works after the container stops:
`sudo docker logs --tail 50 mise`.

### Configuration

| Variable | Default | |
|---|---|---|
| `MEALIE_URL` | `http://mealie:9000` | Mealie's base URL, without `/api`. On TrueNAS use the LAN IP and port you open Mealie with in a browser (e.g. `http://192.168.1.10:30001`); app names and `.local` names don't resolve inside the container |
| `MEALIE_TOKEN` | | Mise's own Mealie API token |
| `MEALIE_VERIFY_TLS` | `true` | Set to `false` to accept any certificate from Mealie, such as a self-signed one |
| `MEALIE_CA_FILE` | | Path inside the container to a PEM certificate to trust for Mealie. Safer than turning verification off |
| `MISE_DB_PATH` | `/data/mise.db` | SQLite file |
| `MISE_SHOPPING_LIST_ID` | | The list Mise's *Add N to shopping list* and cart buttons use. Empty: the household's only list, or each phone asks once. The ID is the part after `/shopping-lists/` in the list's address in Mealie, or see `GET /api/shopping-lists` at `/api/docs`. Trimming watches every list either way |
| `MISE_TRIM_LISTS` | `true` | Take what you have enough of off recipes added to a list from Mealie. `false` leaves Mealie's lists alone |
| `MISE_POLL_SECONDS` | `60` | How often to check Mealie for “I Made This” and checked-off items. `0` turns automatic updates off |
| `MISE_SESSION_CACHE_SECONDS` | `600` | How long a checked sign-in token is trusted before asking Mealie again |
| `MQTT_HOST` | | MQTT broker for Home Assistant, e.g. your Home Assistant's IP. Empty: Home Assistant support is off |
| `MQTT_PORT` | `1883` | |
| `MQTT_USERNAME`, `MQTT_PASSWORD` | | Broker login |
| `MQTT_TLS` | `false` | `true` for a broker that only accepts TLS (usually port 8883) |
| `MQTT_DISCOVERY_PREFIX` | `homeassistant` | Home Assistant's discovery prefix; only change it if you changed it there |
| `MQTT_TOPIC` | `mise` | Where Mise publishes; entity ids start with this |

### Mealie over HTTPS with a self-signed certificate

Mise checks Mealie's certificate by default, so a self-signed one fails with
“Can't trust Mealie's certificate”. Pick one:

- **Trust that certificate (safer).** Put Mealie's certificate (PEM) in Mise's dataset, e.g.
  `/mnt/tank/apps/mise/mealie.pem`, and set `MEALIE_CA_FILE: /data/mealie.pem`. The certificate must
  name the address in `MEALIE_URL` (for an IP, an `IP:` subject alternative name).
- **Turn checking off.** Set `MEALIE_VERIFY_TLS: "false"`. Simple, but anyone on your network who can
  intercept the connection could read Mealie tokens. Fine on a trusted home LAN.

### Open a recipe check from Mealie

`/check/<recipe-slug>` opens a recipe's check directly. In Mealie, add a household
**Recipe Action** of type *link* with URL `http://<mise-address>/check/${slug}` and it appears
in every recipe's menu.

### Barcode scanning

Over plain `http://`, phones won't let a web page use the camera directly, so *Scan* opens the
camera app: take a photo and Mise reads the barcode. Over HTTPS, Scan shows a live camera
view that reads the barcode as soon as it's in frame.

To get HTTPS with Tailscale: in the Tailscale admin console under DNS, turn on MagicDNS and
HTTPS Certificates. Then, where Tailscale runs (for the TrueNAS Tailscale app, prefix with
`sudo docker exec <tailscale container>`):

```sh
tailscale serve --bg --https=8443 http://<truenas-lan-ip>:9925
tailscale serve status   # shows the https://<machine>.<tailnet>.ts.net:8443 address
```

Open that address with Tailscale connected, sign in again and add it to the home screen.

Lookups send only the barcode number to Open Food Facts, once per product; the answer is kept in
`mise.db`. If Open Food Facts doesn't know a product, you type the size the first time.

### Instant updates from Mealie (optional)

The once-a-minute check is enough for most kitchens. To have Mise react right away, add a
household **Notifier** in Mealie (Household → Notifiers) with the URL
`json://<mise-address>:9925/api/hooks/mealie` and tick the *recipe* and *shopping list* events.
Mealie's message only tells Mise to check now; Mise still reads everything from Mealie's API.

## Home Assistant

Mise talks to Home Assistant through an MQTT broker using MQTT discovery, so there's nothing to
install in Home Assistant beyond the broker.

### Set up

1. **Broker.** On Home Assistant OS: Settings → Add-ons → Add-on store → **Mosquitto broker** →
   Install → Start. Home Assistant then offers the **MQTT** integration under Settings → Devices &
   services; click Configure.
2. **A login for Mise.** Settings → People → Users → Add user, e.g. `mise` with a password
   (Mosquitto accepts Home Assistant users). You may need to turn on Advanced mode in your profile
   to see Users.
3. **Point Mise at it.** In the Mise app on TrueNAS (Apps → mise → Edit), add:
   ```yaml
   MQTT_HOST: "192.168.1.20"     # your Home Assistant's IP
   MQTT_USERNAME: "mise"
   MQTT_PASSWORD: "the password"
   ```
   Within a few seconds a **Mise** device appears under Settings → Devices & services → MQTT.

### What you get

| Entity | What it is |
|---|---|
| `sensor.mise_low_or_out` | Foods in the pantry's **Low / Out** section: out, or below their *Running low below* amount. Staples and foods set to *Only when a recipe needs it* never count |
| `sensor.mise_to_put_away` | Checked-off shopping items waiting on the Put away screen |
| `sensor.mise_expiring_soon` | Foods with a use-by date in the next 3 days, or already past it |
| `sensor.mise_shopping_list` | Unchecked items on your Mealie shopping lists (needs `MEALIE_TOKEN`; updates when Mise checks Mealie, every minute) |
| `sensor.mise_last_change` | The latest change, with `user`, `at` and `event_id` |
| `event.mise_activity` | Fires on every change. `event_type` is `cooked`, `bought`, `add`, `use`, `set`, `have`, `undo` or `unit_problem` (a shopping list line Mise couldn't check because a unit doesn't convert); also `summary`, `user`, `event_id`, `can_undo` |
| `button.mise_undo_last_change` | Undoes the latest change that can be undone |
| `button.mise_sync_with_mealie` | Checks Mealie for “I Made This” and checked-off items now |

Each of the four list sensors has the count as its state and these attributes:

- `names`: just the names, in order, for a quick list (`state_attr('sensor.mise_low_or_out', 'names')`).
- `items`: one entry per item with details:
  - Low or out: `food`, `status` (`out` or `low`), `have` (“1.5 sticks”), and `low_below` for low foods. Out foods come first. Also `out` and `low` counts.
  - To put away: `food`, `amount` (what Mise will put in, “2 lb bag”) and `from_list` (the shopping list line).
  - Expiring soon: `food`, `use_by`, `days_left` (negative once past) and `have`, soonest first. Also `expired`.
  - Shopping list: `item` (“2 cups milk”), `list` and `label`, in list order.
- `more`: a very long list is cut to keep within Home Assistant's 16 KB attribute limit, and this
  says how many were left off. The count always includes them.

Earlier versions had a stock sensor per food plus *Running low*, *Use soon* and *Out of*. Mise
removes those from Home Assistant on its first connect after the upgrade; update any automations
or cards that used them.

To undo a specific change, publish its `event_id` to `mise/command/undo`. Changes made from
Home Assistant show as “Home Assistant” in Mise's Activity.

### Example automations

Paste these in Settings → Automations → ⋮ → Edit in YAML. Replace `notify.mobile_app_your_phone`
with your phone's notify action.

**“Taken out for …” with an Undo button**, plus the automation that handles the tap:

```yaml
alias: Mise – taken out for a recipe
triggers:
  - trigger: state
    entity_id: event.mise_activity
    not_from: ["unavailable"]   # not when Home Assistant or Mise restarts
conditions:
  - "{{ trigger.to_state.attributes.event_type == 'cooked' }}"
actions:
  - action: notify.mobile_app_your_phone
    data:
      title: Pantry
      message: "{{ trigger.to_state.attributes.summary }}"
      data:
        tag: mise-cooked
        actions:
          - action: "MISE_UNDO_{{ trigger.to_state.attributes.event_id }}"
            title: Undo
```

```yaml
alias: Mise – undo from a notification
triggers:
  - trigger: event
    event_type: mobile_app_notification_action
conditions:
  - "{{ trigger.event.data.action is string and trigger.event.data.action.startswith('MISE_UNDO_') }}"
actions:
  - action: mqtt.publish
    data:
      topic: mise/command/undo
      payload: "{{ trigger.event.data.action[10:] }}"
```

**A unit Mise can't convert**, so you fix it before you shop:

```yaml
alias: Mise – unit to fix
triggers:
  - trigger: state
    entity_id: event.mise_activity
    not_from: ["unavailable"]
conditions:
  - "{{ trigger.to_state.attributes.event_type == 'unit_problem' }}"
actions:
  - action: notify.mobile_app_your_phone
    data:
      title: "Pantry: fix a unit"
      message: "{{ trigger.to_state.attributes.summary }}"
      data:
        tag: mise-unit-problem
        url: https://your-mise-address/   # opens Mise; the Pantry banner has Fix units
```

**Morning pantry check:**

```yaml
alias: Mise – morning pantry check
triggers:
  - trigger: time
    at: "08:00:00"
conditions:
  - "{{ states('sensor.mise_low_or_out') | int(0) + states('sensor.mise_expiring_soon') | int(0) > 0 }}"
actions:
  - action: notify.mobile_app_your_phone
    data:
      title: Pantry
      message: >-
        {% set low = state_attr('sensor.mise_low_or_out', 'names') or [] %}
        {% set soon = state_attr('sensor.mise_expiring_soon', 'names') or [] %}
        {% if low %}Low or out: {{ low | join(', ') }}. {% endif %}
        {% if soon %}Use soon: {{ soon | join(', ') }}.{% endif %}
```

**Nudge to finish putting things away:**

```yaml
alias: Mise – put-away reminder
triggers:
  - trigger: numeric_state
    entity_id: sensor.mise_to_put_away
    above: 0
    for: "02:00:00"
actions:
  - action: notify.mobile_app_your_phone
    data:
      title: Pantry
      message: >-
        {{ states('sensor.mise_to_put_away') }} items from the shopping trip are waiting to be
        put away. Anything left goes in with its usual size after a day.
```

### Example dashboard card

Edit a dashboard → Add card → Manual, and paste:

```yaml
type: vertical-stack
cards:
  - type: glance
    entities:
      - entity: sensor.mise_low_or_out
        name: Low / out
      - entity: sensor.mise_to_put_away
        name: Put away
      - entity: sensor.mise_expiring_soon
        name: Expiring
      - entity: sensor.mise_shopping_list
        name: To buy
  - type: markdown
    title: Pantry
    content: |
      {% set e = 'sensor.mise_low_or_out' %}
      **Low or out ({{ states(e) }})**
      {%- for i in state_attr(e, 'items') or [] %}
      - {{ i.food }}: {{ 'out' if i.status == 'out' else i.have ~ ' (low below ' ~ i.low_below ~ ')' }}
      {%- else %}
      - Nothing
      {%- endfor %}

      {% set e = 'sensor.mise_expiring_soon' %}
      **Expiring soon ({{ states(e) }})**
      {%- for i in state_attr(e, 'items') or [] %}
      - {{ i.food }}: {{ 'expired ' ~ (-i.days_left) ~ ' d ago' if i.days_left < 0 else 'today' if i.days_left == 0 else 'in ' ~ i.days_left ~ ' d' }} ({{ i.use_by }})
      {%- else %}
      - Nothing
      {%- endfor %}

      {% set e = 'sensor.mise_to_put_away' %}
      **To put away ({{ states(e) }})**
      {%- for i in state_attr(e, 'items') or [] %}
      - {{ i.food }}{{ ': ' ~ i.amount if i.amount }}
      {%- else %}
      - Nothing
      {%- endfor %}

      {% set e = 'sensor.mise_shopping_list' %}
      **Shopping list ({{ states(e) }})**
      {%- for n in state_attr(e, 'names') or [] %}
      - {{ n }}
      {%- else %}
      - Nothing
      {%- endfor %}

      {% if state_attr(e, 'more') %}_…and {{ state_attr(e, 'more') }} more_{% endif %}
```

## API

Mise's HTTP API (the same one the web app uses) is described by an OpenAPI 3.1 spec:

- **Explorer:** open `http://<mise-address>:9925/api` (redirects to `/api/docs`). Click
  **Authorize** and paste your Mealie API token to try calls. They act on your real pantry.
- **Spec:** `/api/openapi.json` on a running Mise, and [`openapi.json`](openapi.json) in this repo.

The spec is generated by FastAPI from the routes and request models in `mise/app.py` and the
response models in `mise/schemas.py`. The copy in the repo is checked by a test, so after changing an
endpoint run `python -m mise.openapi` and commit the updated `openapi.json`. The response models only
describe what the routes send; they don't reshape it. Tests check every response against them, and
compare each endpoint's JSON with a recording in `tests/golden/wire_format.json`, so the phone app and
Home Assistant see the same bytes whatever the spec says. If you change a payload on purpose, update
the model and re-record with `MISE_RECORD_WIRE=1 pytest tests/test_wire_format.py`. Swagger UI is served from `mise/static/swagger-ui/` rather than a CDN,
so the explorer works on the LAN without internet; `scripts/update-swagger-ui.sh <version>` updates it.

## Development

```sh
python -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/pytest -q
MEALIE_URL=http://localhost:9000 MEALIE_TOKEN=… MISE_DB_PATH=./data/mise.db \
  .venv/bin/uvicorn mise.main:app --reload --port 9925
```

All Mealie calls live in `mise/mealie.py` (checked against Mealie v3.31), so an API change in
Mealie is a single fix. Tests run against a fake Mealie (`tests/conftest.py`).

## Roadmap

1. Mealie alone. *(done)*
2. Stock and recipe check. *(done)*
3. Automatic updates: “I Made This” deducts stock with Undo; checking items off fills a put-away
   tray, auto-confirmed after 24 h; low-stock minimums. *(done)* Still to come: on-hand flags
   sync back to Mealie, live updates between phones.
4. Barcodes (Open Food Facts) *(done)* and **Home Assistant over MQTT** — this release.
5. Smarter planning: food matching rules, week shortfall from the meal plan, use-it-soon,
   what can we cook now, locations and freezer, leftovers.
