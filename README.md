# Mise

Pantry quantities for [Mealie](https://mealie.io), the self-hosted recipe manager. Mealie stays
in charge of recipes, foods, units and the shopping list. Mise adds the one thing Mealie doesn't
track: how much of each food you actually have. With that it can tell you whether you have
enough for a recipe, put only what's missing on the shopping list, and take ingredients out of
stock when you cook.

It's a web app that works in any modern browser: on a phone, on a tablet mounted in the kitchen,
or on a computer. On a phone or tablet, add it to your home screen and it opens like an app.
There's nothing to install from an app store.

<p>
  <img src="docs/images/pantry.png" width="260" alt="The Pantry screen: a Low / Out section with milk and sugar out and flour running low, then foods grouped by type">
  &nbsp;
  <img src="docs/images/recipe-check.png" width="260" alt="A recipe check for buttermilk pancakes: buttermilk is out, butter, egg, flour and sugar are enough, baking soda is a staple">
</p>

## What it does

- **Keeps count of the foods that matter.** Track amounts for the foods you cook with most
  (flour, eggs, rice), in the units you buy and cook with. Everything else is simply *have* or
  *out*, and staples like salt and oil are always assumed on hand.
- **Checks a recipe.** Each ingredient shows have / need / short, scaled to the servings you
  pick: “Flour: have 2.4 c, need 3 c, short 0.6 c”.
- **Adds only what's missing to the shopping list.** Shortfalls go to your Mealie shopping list,
  rounded up to what you'd buy (0.6 c of flour becomes one 2 lb bag). You can also use Mealie's
  own *Add to shopping list* button on a recipe: within a minute, Mise automatically prunes what it
  added down to only the ingredients you're short on, and only the amounts you're missing.
- **Manages the shopping list.** Add, change and check off your Mealie shopping list without leaving
  Mise, next to what you already have.
- **Takes it out when you cook.** Tap *I Made This* in Mealie (or *We made this* in Mise) and the
  recipe's counted ingredients come out of stock, with Undo.
- **Puts it back when you shop.** Items you check off the shopping list wait on a *Put away*
  screen so you can confirm the amount you actually bought.
- **Scans barcodes.** Mise looks products up on [Open Food Facts](https://world.openfoodfacts.org)
  and remembers each package size, so the next scan of that product goes straight into stock.
- **Fills a Kroger pickup cart (optional).** Review your shopping list as Kroger products, then add
  all or some of it to your cart. You pick a time and pay in Kroger's app.
- **Works with Home Assistant (optional).** Sensors for low or out foods, things to put away,
  things expiring soon and the shopping list, plus notifications with an Undo button.
- **Shared by the household.** Everyone signs in with their own Mealie account, sees the same
  pantry, and every change records who made it.

## Words Mise uses

| Word | Meaning |
|---|---|
| **Counted food** | A food Mise tracks an amount for, like “6.5 sticks” of butter. |
| **Have / out food** | A food Mise only tracks as have it or don't, like a jar of cumin. One recipe doesn't use it up. |
| **Staple** | A food that's always assumed on hand (salt, oil, spices). It never shows as short. |
| **Usual size** | The package you normally buy a food in, like a 4 lb bag of sugar. Shortfalls are rounded up to it. |
| **Put away** | The screen where checked-off shopping items wait until you confirm how much went into the pantry. |
| **Household** | Mealie's word for the people who share recipes, shopping lists and now a pantry. |

## How it works

```
browser (phone, tablet, computer) ──► Mise :9925 ──► Mealie API (/api)
                                        │
                                        └── SQLite database: /data/mise.db
```

- **Sign-in.** Each person signs in with **their own Mealie API token** (in Mealie: your profile →
  *API Tokens*). Mise checks it with Mealie, acts as that person in Mealie, and shows their name in
  Activity.
- **Background checks.** Mise has its own token (`MEALIE_TOKEN`) for background work. Once a
  minute it asks Mealie for new “I Made This” entries and checked-off shopping items. Without
  that token, nothing updates automatically. Only what happens after Mise starts watching counts,
  so old history is never deducted.
- **Mealie stays in charge.** Foods and units are always Mealie's own records, so names never
  drift apart. For foods Mise doesn't track yet, the recipe check falls back to Mealie's own
  on-hand flag.

### The pantry

- **Grouped by food type.** The pantry is split into collapsible sections (Baking, Grains & pasta,
  Canned & jarred, Spices, Dairy & eggs, Produce…). Mise guesses each food's type from its name
  (garlic is Produce, garlic powder is Spices); pick another, or make up your own, on the food's
  screen. A *Low / Out* section stays pinned on top, and search opens every section. Store aisles
  stay in Mealie's food labels.
- **Restock, or don't.** Every food starts out set to *Restock*. Set foods you only buy for one
  recipe (saffron, fish sauce) to *Don't restock*, on the food's screen or with the bell button on
  its Low / Out row. They leave Low / Out and Home Assistant's low-or-out sensor, but recipes that
  need them still show them as short.
- **New, renamed and removed foods.** When Mealie has no food by the name you type, *Create* adds
  it to Mealie's foods. On a food's screen, *Rename or change food* moves its stock, units and
  barcodes to another Mealie food, and *Remove from pantry* clears it from Mise. Neither renames
  nor deletes the Mealie food itself, since recipes may use it.
- **Activity and undo.** Every change records who made it, and Undo works even after later
  changes.

### The shopping list

The **List** tab is your Mealie shopping list. Mealie still holds it: every change is saved straight to
Mealie, and changes made in Mealie or on another phone show up within about 10 seconds.

- **Add** by typing, with an amount if you like: "onions", "2 lb onions", "paper towels". Foods are
  suggested as you type. A food with no amount goes on as the size you usually buy.
- **Check off** what you've got. It moves to *Checked off* and to *Put away*. *Clear* removes checked
  items from the list, and they still wait on *Put away*.
- **Tap an item** to change its amount or note, move it to another list, or delete it.
- Items are grouped by food type, and show what's already in your pantry.

Creating and renaming lists, and sorting by hand, stay in Mealie. Changing the list needs a connection
to Mise.

### Recipes and the shopping list

- **Can't check.** Ingredients that aren't linked to a Mealie food are marked *can't check*
  instead of guessed. Running Mealie's ingredient parser on the recipe usually fixes that.
- **Shortfall button.** On a recipe in Mise's Recipes tab, *Add N to shopping list* (shown only
  when something is short or out) adds only what's missing. Mealie merges it into an existing line
  for the same food instead of adding a duplicate.
- **One food at a time.** The list button on any pantry row puts that food on the list: counted
  foods as one of their usual size, have/out foods and staples with no amount. On a recipe, each
  ingredient's list button adds the amount the recipe calls for, even if you have it. It turns
  green with a check when that food is already on one of the household's lists; tapping it says
  what's there and offers *Add more*.
- **Mealie's own button.** When anyone adds a recipe to a list in Mealie, Mise takes off what you
  have enough of and cuts the rest to the shortfall, within a minute. Only what a recipe newly adds
  is checked, so anything you put back by hand stays. When one food lands on the list more than
  once in different units (1 cup of sugar for a cake, 2 tbsp for its topping), Mise adds them up
  and leaves a single line.
- **Units it can't convert.** If a recipe wants, say, a *can* of sugar and sugar has no can size,
  Mise can't know how much to buy. It leaves those lines alone and flags them: the line in Mealie
  gets a “⚠ Mise can't convert can for Sugar” note, the Pantry shows a *Fix units* banner, and Home
  Assistant gets a `unit_problem` event. Once you add the unit, the lines are trimmed within a
  minute.
- **Seeing every list in Mealie.** Shopping lists belong to the whole household, but Mealie only
  shows the lists you created until you tick *Show all* on its Shopping Lists page (once per
  browser).

### Cooking and shopping

- **Cooking.** *I Made This* takes the recipe's counted ingredients out of stock right away, and
  the Pantry screen shows what was taken, with Undo. Have/out foods and staples aren't touched.
- **Putting away.** Each checked-off item lands on the *Put away* screen with a suggested amount
  (the item's own quantity, or that many of the food's usual size). Confirm or fix it there.
  Anything left for a day goes in with the suggestion.
- **Barcodes.** Tap *Scan* and photograph a barcode (or type its number). The first time, Mise asks
  which Mealie food it is and how much is in it (“454 g”, “4” sticks, “1 box”). After that the same
  barcode goes straight into stock. Scanning on the Put away screen fills in what you actually
  bought.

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

## Installation

### Before you start

- **Mealie v3** running and reachable from where Mise will run. Mise is tested against Mealie
  v3.31.
- **A machine that runs Docker containers** (with Docker Compose), such as a home server or NAS.
  The published image is built for x86-64 (amd64). On an ARM machine such as a Raspberry Pi,
  build the image yourself (see below).
- **A Mealie API token for Mise.** In Mealie, sign in as the user Mise should act as in the
  background (a dedicated “mise” user is tidiest, but any user works), open your profile →
  *API Tokens*, and create one.
- **Optional:** an MQTT broker and Home Assistant, for the [Home Assistant](#home-assistant)
  sensors.

### Docker Compose

1. Save this as `compose.yaml` in a new folder (it's also [`compose.yaml`](compose.yaml) in this
   repository), and change the values marked `CHANGE ME`:

   ```yaml
   services:
     mise:
       image: ghcr.io/ubunfu/mise:latest
       # build: .                       # or build the image yourself from a clone of this repo
       container_name: mise
       restart: unless-stopped
       ports:
         - "9925:9925"
       environment:
         MEALIE_URL: "http://192.168.1.10:9000"     # CHANGE ME: Mealie's address, without /api
         MEALIE_TOKEN: "paste-a-mealie-api-token"   # CHANGE ME: Mise's own token
         TZ: "America/New_York"                     # CHANGE ME: your time zone
       volumes:
         - mise-data:/data                          # where mise.db lives

   volumes:
     mise-data:
   ```

   `MEALIE_URL` must be an address the *container* can reach. If Mealie runs in the same Compose
   file, its service name works (`http://mealie:9000`). Otherwise use the machine's IP and port,
   since `.local` names usually don't resolve inside a container.

2. Start it: `docker compose up -d`. Check it with `docker compose logs mise`.

3. Open `http://<server-ip>:9925` in a browser, sign in with **your own** Mealie API token (not
   Mise's), and on a phone or tablet use the browser's *Add to Home Screen*. Each person in the
   household signs in with their own token. A shared kitchen tablet can use any one person's
   token, or a token for a "kitchen" Mealie user, so Activity shows who did what.

**Updating:** `docker compose pull && docker compose up -d`.
**Backups:** back up the `mise-data` volume (it holds a single file, `mise.db`) along with Mealie.

> [!NOTE]
> Mise runs as user ID 568 inside the container. The named volume above takes care of
> permissions. If you mount a host folder instead (`/srv/mise:/data`), give it to that user
> first: `sudo chown -R 568:568 /srv/mise`. Otherwise Mise restarts over and over and its log
> says it can't write its database.

### TrueNAS SCALE

TrueNAS SCALE runs the same Compose setup through **Install via YAML**. These steps add the
TrueNAS-specific parts to the Docker Compose steps above.

1. **Make a dataset for the database**, e.g. `tank/apps/mise`. In Datasets, select the parent
   dataset → **Add Dataset**, name it `mise`, set **Dataset Preset** to **Apps**, and save. The
   Apps preset gives the `apps` group (ID 568), which Mise runs as, write access. If you use an
   existing dataset instead, select it → Permissions → **Edit** and give the `apps` user or group
   write access there.

2. **Install it.** Apps → Discover Apps → ⋮ → **Install via YAML**, paste this (also in
   [`deploy/truenas-compose.yaml`](deploy/truenas-compose.yaml)), and fill in the `CHANGE ME`
   values:

   ```yaml
   services:
     mise:
       image: ghcr.io/ubunfu/mise:latest
       pull_policy: always              # fetch the newest :latest on every deploy/restart
       container_name: mise
       restart: unless-stopped
       ports:
         - "9925:9925"
       environment:
         MEALIE_URL: "http://192.168.1.10:30001"    # CHANGE ME: the IP:port you open Mealie with in a browser
         MEALIE_TOKEN: "paste-a-mealie-api-token"   # CHANGE ME: Mise's own token
         TZ: "America/New_York"                     # CHANGE ME
       volumes:
         - /mnt/tank/apps/mise:/data                # CHANGE ME: the dataset from step 1

   x-portals:                           # gives the app TrueNAS's "Web UI" button
     - name: Web UI
       scheme: http
       host: 0.0.0.0
       port: 9925
       path: /
   ```

   Compared with plain Compose, there are three differences:
   - `MEALIE_URL` must be the **LAN IP and port** you open Mealie with in a browser. TrueNAS app
     names and `.local` names don't resolve inside the container.
   - The volume is a **dataset path**, so `mise.db` is covered by your snapshots and backups.
   - `x-portals` adds the **Web UI** button. TrueNAS reads it only when the app is first
     installed, so if you add it later, delete the app and install it again. Your data stays in
     the dataset.

3. Open `http://<truenas>:9925` (or its Tailscale name) in a browser, sign in, and on a phone or
   tablet *Add to Home Screen*.

**Updating:** with `pull_policy: always`, restarting the app (or Apps → mise → Update) fetches the
newest image. **Backups:** include the dataset in the same job that backs up Mealie.
**Changing settings:** Apps → mise → Edit.

If the app keeps restarting, read its log from System → Shell, which still works after the
container stops: `sudo docker logs --tail 50 mise`. The usual cause is the dataset's permissions (step 1).

### Configuration

Set these under `environment:` in the Compose file.

| Variable | Required? | Default | |
|---|---|---|---|
| `MEALIE_URL` | **Required** | `http://mealie:9000` | Mealie's base URL, without `/api`. Must be reachable from inside the container (see above). You can leave it out only if Mealie runs in the same Compose file as a service named `mealie` on port 9000 |
| `MEALIE_TOKEN` | **Required** | | Mise's own Mealie API token, for background checks. Mise starts without it, but then nothing updates automatically (“I Made This”, checked-off items, shopping list trimming, the Home Assistant shopping list sensor) |
| `MEALIE_VERIFY_TLS` | Optional | `true` | Set to `false` to accept any certificate from Mealie, such as a self-signed one |
| `MEALIE_CA_FILE` | Optional | | Path inside the container to a PEM certificate to trust for Mealie. Safer than turning verification off |
| `MISE_DB_PATH` | Optional | `/data/mise.db` | SQLite file |
| `MISE_SHOPPING_LIST_ID` | Optional | | The list Mise's shopping list buttons add to. Empty: the household's only list, or each device asks once. See [below](#choosing-the-shopping-list) |
| `MISE_TRIM_LISTS` | Optional | `true` | Take what you have enough of off recipes added to a list from Mealie. `false` leaves Mealie's lists alone |
| `MISE_POLL_SECONDS` | Optional | `60` | How often to check Mealie for “I Made This” and checked-off items. `0` turns automatic updates off |
| `MISE_SESSION_CACHE_SECONDS` | Optional | `600` | How long a checked sign-in token is trusted before asking Mealie again |
| `KROGER_CLIENT_ID`, `KROGER_CLIENT_SECRET` | Optional | | Your own keys from Kroger's developer site, for the Shop tab. Empty: no Shop tab. See [Kroger pickup](#kroger-pickup) |
| `MQTT_HOST` | Optional | | MQTT broker for Home Assistant, e.g. your Home Assistant's IP. Empty: Home Assistant support is off |
| `MQTT_PORT` | Optional | `1883` | |
| `MQTT_USERNAME`, `MQTT_PASSWORD` | Optional | | Broker login, if your broker needs one (the Home Assistant Mosquitto app does) |
| `MQTT_TLS` | Optional | `false` | `true` for a broker that only accepts TLS (usually port 8883) |
| `MQTT_DISCOVERY_PREFIX` | Optional | `homeassistant` | Home Assistant's discovery prefix; only change it if you changed it there |
| `MQTT_TOPIC` | Optional | `mise` | Where Mise publishes; entity ids start with this |
| `TZ` | Optional | `UTC` | Your time zone, e.g. `America/New_York`, so "today" for use-by dates (the Expiring soon sensor) matches your clock |

#### Choosing the shopping list

`MISE_SHOPPING_LIST_ID` is the part after `/shopping-lists/` in the list's address in Mealie (or
see `GET /api/shopping-lists` in Mealie's `/api/docs`). It only picks where Mise's buttons add
things. Trimming watches every list either way.

### HTTPS with Tailscale

Mise serves plain `http://` on port 9925. Putting HTTPS in front of it lets phones and tablets
use the live camera for [barcode scanning](#barcode-scanning), and with Tailscale you
can also reach Mise away from home. Any HTTPS reverse proxy in front of port 9925 works; this
section uses [Tailscale](https://tailscale.com).

First, turn on MagicDNS and HTTPS Certificates in the Tailscale admin console under DNS. Then set
up Tailscale Serve one of two ways. Both give you `https://<machine>.<tailnet>.ts.net:9926`,
forwarded to Mise on port 9925.

#### With a command

Use this where Tailscale is installed directly on the server or another always-on computer on
your network:

```sh
tailscale serve --bg --https=9926 http://<server-lan-ip>:9925
tailscale serve status   # shows the https://<machine>.<tailnet>.ts.net:9926 address
```

Tailscale remembers this across restarts. `tailscale serve --https=9926 off` removes it.

#### With a `serve.json` file

Use this where Tailscale runs in a container, such as the official `tailscale/tailscale` image or
the TrueNAS Tailscale app. The container applies the file every time it starts, so the setting
can't get lost when the container is recreated:

```json
{
  "TCP": {
    "9926": { "HTTPS": true }
  },
  "Web": {
    "${TS_CERT_DOMAIN}:9926": {
      "Handlers": {
        "/": { "Proxy": "http://<server-lan-ip>:9925" }
      }
    }
  }
}
```

1. Save it as `serve.json` in a folder of its own, and mount that **folder** into the Tailscale
   container, e.g. at `/serve`. Mount the folder, not the file, so Tailscale notices when you
   edit it.
2. Set the Tailscale container's environment variable `TS_SERVE_CONFIG=/serve/serve.json`.
3. Restart the Tailscale container.

Leave `${TS_CERT_DOMAIN}` as it is: Tailscale fills in the machine's name. The port must match in
both places (`"9926"` under `TCP` and `:9926` under `Web`). To serve something else too, such as
Mealie, add another port under `TCP` and another entry under `Web`.

On TrueNAS: make a dataset for the file (e.g. `tank/apps/tailscale-serve`), then Apps →
tailscale → Edit. Add the environment variable from step 2, and under Storage add the dataset as
a host path mounted at `/serve`.

Open the `https://…:9926` address with Tailscale connected, sign in again and add it to the
home screen.

### Optional extras

#### Mealie over HTTPS with a self-signed certificate

Mise checks Mealie's certificate by default, so a self-signed one fails with
“Can't trust Mealie's certificate”. Pick one:

- **Trust that certificate (safer).** Put Mealie's certificate (PEM) in Mise's data folder, e.g.
  `/mnt/tank/apps/mise/mealie.pem`, and set `MEALIE_CA_FILE: /data/mealie.pem`. The certificate must
  name the address in `MEALIE_URL` (for an IP, an `IP:` subject alternative name).
- **Turn checking off.** Set `MEALIE_VERIFY_TLS: "false"`. Simple, but anyone on your network who can
  intercept the connection could read Mealie tokens. Fine on a trusted home LAN.

#### Barcode scanning

Over plain `http://`, phones and tablets won't let a web page use the camera directly, so *Scan*
opens the camera app: take a photo and Mise reads the barcode. Over HTTPS, Scan shows a live
camera view that reads the barcode as soon as it's in frame. See
[HTTPS with Tailscale](#https-with-tailscale) for one way to set that up.

On a wall-mounted tablet running a kiosk browser such as Fully Kiosk Browser, also allow camera
access in the kiosk app's own settings (in Fully: Web Content Settings → Enable Webcam Access),
or Scan says it can't use the camera.

Lookups send only the barcode number to Open Food Facts, once per product; the answer is kept in
`mise.db`. If Open Food Facts doesn't know a product, you type the size the first time.

#### Kroger pickup

The **Shop** tab turns a Mealie shopping list into Kroger products and adds them to your pickup
cart. It uses Kroger's free developer API, so you register your own app with Kroger once:

1. Create an account on [Kroger's developer site](https://developer.kroger.com) (separate from your
   shopping account) and open **Manage → Apps → Register**.
2. Fill in the form:
   - **Name:** something no other app uses, without “Kroger” in it. “Mise” on its own is taken, so
     try “Mise” plus your initials.
   - **Environment:** Production. It can't be changed later.
   - **API products:** the public Products, Locations and Cart APIs.
   - **Web Redirect URL:** the exact address you open Mise at, plus `/api/kroger/callback`, such as
     `https://nas.example.ts.net:9926/api/kroger/callback`. If you open Mise at more than one
     address, add each one you'll sign in from.
   - **Homepage and logo:** optional. If you fill them in, use the same domain as the redirect URL.

   If registering fails with only “403 Forbidden”, the name is probably taken or the logo is on a
   different domain.
3. Copy the client secret straight away, since Kroger shows it only once.
4. Add both keys to Mise's `environment:` and restart Mise:
   ```yaml
   KROGER_CLIENT_ID: "your-client-id"
   KROGER_CLIENT_SECRET: "your-client-secret"
   ```
5. Open the new **Shop** tab, sign in to Kroger and pick your store. One sign-in covers the
   household: everyone sends to that account's cart.

How it works:

- **Review first.** Each item shows a Kroger product, its price and how many packages cover the
  amount on your list. Untick what you don't want, change the count, or tap *Change* to pick another
  product. Nothing is added until you tap *Add to Kroger cart*.
- **Sold by weight.** For things priced by the pound, like loose onions, Mise estimates what each one
  costs from its average weight and marks the price as an estimate. You pay for the actual weight.
- **Choosing products.** Mise suggests a product from a barcode you've scanned, or else Kroger's
  first search result. *Always use this* or *Change* saves your choice for that food.
- **Stays current.** While the Shop tab is open, changes to the list, from Mealie or another phone,
  show up within about 10 seconds. What you've ticked and counted stays.
- **After sending.** Items stay unchecked on your list, marked *Sent*, and start unticked so nobody
  adds them twice. Check them off once you have them, and they go to *Put away* as usual.
- **Finish in Kroger.** Kroger's API can only add to a cart. It can't show the cart, remove things,
  pick a time or pay. Pickup uses the store selected in your Kroger account, so choose the same
  store there.
- **What's stored.** The Kroger sign-in (a token, not your password) is kept unencrypted in
  `mise.db`; it can add to the cart but not order. *Disconnect Kroger* deletes it. To follow Kroger's
  [acceptable use rules](https://developer.kroger.com/documentation/public/getting-started/acceptable-use),
  Mise otherwise saves only your store, the products you choose, and which list items were sent.

#### Open a recipe check from Mealie

`/check/<recipe-slug>` opens a recipe's check directly. In Mealie, add a household
**Recipe Action** of type *link* with URL `http://<mise-address>/check/${slug}` and it appears
in every recipe's menu.

#### Instant updates from Mealie

The once-a-minute check is enough for most kitchens. To have Mise react right away, add a
household **Notifier** in Mealie (Household → Notifiers) with the URL
`json://<mise-address>:9925/api/hooks/mealie` and tick the *recipe* and *shopping list* events.
Mealie's message only tells Mise to check now; Mise still reads everything from Mealie's API.

## Home Assistant

This part is optional. It puts your pantry into [Home Assistant](https://www.home-assistant.io)
so you can get phone notifications (“Taken out for pancakes: 2 c flour… Undo”), a morning “low or
out” summary, or a pantry card on a dashboard.

Mise talks to Home Assistant over **MQTT**, a lightweight messaging system many smart-home devices
use. A small server called a **broker** passes messages between them. Mise announces itself to the
broker, and Home Assistant picks it up automatically as a device (this is called *MQTT discovery*),
so there's nothing to install in Home Assistant beyond the broker.

### Set up

1. **Broker.** On Home Assistant OS, install the official **Mosquitto broker**: Settings → Apps
   (called Add-ons before Home Assistant 2026.2) → open the store → Mosquitto broker → Install →
   Start. Home Assistant then offers the **MQTT** integration under Settings → Devices & services;
   click Configure. If you run Home Assistant in a plain container, which has no Apps, run
   Mosquitto yourself (for example as another container) and add the MQTT integration pointing
   at it.
2. **A login for Mise.** Settings → People → Users → Add user, e.g. `mise` with a password
   (the Mosquitto app accepts Home Assistant users). You may need to turn on Advanced mode in your
   profile to see Users. With your own Mosquitto, add a user to its password file instead.
3. **Point Mise at it.** Add these to Mise's `environment:` (on TrueNAS: Apps → mise → Edit) and
   restart Mise:
   ```yaml
   MQTT_HOST: "192.168.1.20"     # your Home Assistant's (or broker's) IP
   MQTT_USERNAME: "mise"
   MQTT_PASSWORD: "the password"
   ```
   Within a few seconds a **Mise** device appears under Settings → Devices & services → MQTT.

### What you get

| Entity | What it is |
|---|---|
| `sensor.mise_low_or_out` | Foods in the pantry's **Low / Out** section: out, or below their *Running low below* amount. Staples and foods set to *Don't restock* never count |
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

To undo a specific change, publish its `event_id` to `mise/command/undo`. Changes made from
Home Assistant show as “Home Assistant” in Mise's Activity.

### Example automations

To use one: Settings → Automations & scenes → Create automation → Create new automation, then
⋮ (top right) → Edit in YAML, paste, and save.

- **Your phone's notify action.** Each example sends a notification with
  `notify.mobile_app_your_phone`. Yours is named after your phone in the Home Assistant
  companion app, such as `notify.mobile_app_pixel_8`. To find it, go to Developer tools → Actions
  and type `notify.mobile_app`. Replace the placeholder with it.
- **The `{{ … }}` parts** are Home Assistant templates: small expressions that fill in live values,
  such as the summary of what was cooked. You can paste them as they are.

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

Working on Mise itself? See [CONTRIBUTING.md](CONTRIBUTING.md).

## Upgrade notes

- **Home Assistant entities.** Earlier versions had a stock sensor per food plus *Running low*,
  *Use soon* and *Out of* sensors. Mise removes those from Home Assistant on its first connect
  after the upgrade, so update any automations or cards that used them to the
  [current sensors](#what-you-get).

## Roadmap

Done so far: stock and the recipe check, automatic updates from “I Made This” and the shopping
list, low-stock amounts, barcodes, and Home Assistant over MQTT.

Still to come:

- On-hand flags synced back to Mealie, and live updates between devices.
- Smarter planning: food matching rules, the week's shortfall from the meal plan, use-it-soon,
  what can we cook now, locations and freezer, leftovers.
