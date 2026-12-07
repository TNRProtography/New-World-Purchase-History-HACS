# New World shopping for Home Assistant (unofficial)

Brings your own New World shops, online and in store, into Home Assistant: what you bought, how much, when and where. Each person adds their own account, so one Home Assistant can show several people's shops.

**This is not made or supported by New World or Foodstuffs.** It reads your account the way your browser does, through parts of their website that are not meant for other software. It can stop working whenever they change the site, their terms forbid reverse engineering their service, and they can end an account's access for any reason. Using it is your decision.

**Status: version 0.4.0, experimental.** Reading shops has been used against the real site: it has fetched in-store shops with their items and pictures. Signing in with an email and password is new in this version. It was written from the Club+ login page's own code and passes its tests against a stand-in for Club+ and New World, and the Club+ half (the pass, the password and the one-time code) has since worked against the real site. The last step, where New World starts its session, was corrected in 0.2.1 from New World's own page code and **has not yet been confirmed against the real site**.

## What you get

For each account:

| Entity | What it shows |
| --- | --- |
| Last shop | Date and time of the latest shop. Attributes: store, total, source (in store or online), number of items, and the items. |
| Shops kept | How many shops are stored, plus a short list of the latest 20 and any problem from the last check. |
| Spent in 30 days | Total of the shops in the last 30 days, in NZD. |

Each item keeps: name, brand, quantity, unit (each or kg), price, category and all categories, barcode, product id and a picture address. Weighed items arrive from New World in grams and are shown in kilograms.

Not kept, because New World's data doesn't include it: the cashier.

Not done yet: online orders are listed with their date, store and total, but their items are not fetched.

### When a new shop appears

The integration fires an event called `new_world_order`:

```yaml
event_type: new_world_order
data:
  account: Dean
  backfill: false        # true for shops found the first time the account is checked
  order:
    id: 11-STORE-NW-12345678901234
    time: "2026-12-01T17:30:00.000+13:00"
    source: IN_STORE
    store: New World Greymouth
    total: 5.48
    item_count: 2
    items:
      - name: Red Capsicum
        quantity: 1
        unit: each
        price: 2.49
        category: Vegetables
        image: https://a.fsimg.co.nz/product/retail/fan/image/400x400/5046503.png
```

### Actions

- `new_world.get_orders` returns the stored shops, newest first. Optional: `account`, `since`, `limit`.
- `new_world.refresh` checks straight away. Optional: `account`.

## Price tracker (new in 0.3.0)

Follow the price of products you choose at the New World stores you choose, once a day. It needs no sign-in.

**Add it:** in Home Assistant go to **Settings, Devices and services, New World, Add service** and choose **Track product prices**. Name your first watch list, pick its store and choose whether to also track the Club+ price there. Then add products: type what you're looking for, or paste a product page's address, and tick what you want. When you're done, leave the box empty and press Submit.

**Add products from the watch list's page:** each watch list has its own page (Settings, Devices and services, New World, then the list). Its controls are:

- **Find a product:** type words or paste a product link, and press Enter.
- **Search results:** what was found, with the first already picked. Pick another if you like.
- **Add to watch list:** adds the picked product. Its price shows straight away.
- **Product to remove** and **Remove from watch list:** take a product off the list. Its price history is kept.

**Change everything else:** open the **Price tracker** entry and press **Configure**. With one watch list it opens straight into it. There you can:

- make more watch lists, rename or delete them
- add products by searching (with pictures, size and today's price) or by pasting a product page's address in the same box
- add more stores to a list. A list is linked: every product on it is followed at every one of its stores
- turn the Club+ price on or off for each store on each list, or remove stores
- check prices now

Changes are kept when you choose **Save and close**. When you remove products, stores or a list, you're asked whether to keep or delete their price history.

**What you get, for each product at each store on a list:**

| Entity | What it shows |
| --- | --- |
| *Product* *Store* | What you pay for one, in NZD. Where the list tracks Club+ at that store this is the Club+ price; elsewhere it is the price without Club+. A deal such as "2 for $8" counts as $4.00 each. For things sold by weight it is per kg. |
| *Product* cheapest | On lists with more than one store: the lowest of what you pay at each store, and which store has it. |

`price_is` says which price the sensor shows. Where it is the Club+ price, `price_without_club` and `club_saves` (how much less Club+ is) are attributes too, and the 31-day figures and graph are of the Club+ price.

Attributes include the shelf price, the deal spelled out ("2 for $8.00: you pay $8.00 for 2, $4.00 each") and what you pay to get it, the unit price, the lowest, highest and average price over the last 31 days, the day of the lowest, `lowest_in_31_days` (true when today's price is the lowest of the last 31 days), and the product's picture. Prices are kept as long-term statistics, so Home Assistant's history graphs show them over months.

If you've also added an account, the latest time anyone bought the product is shown too: when, where, by whom, what was paid each, and how that compares with that store's lowest and average price in the 31 days before. Only purchases made after tracking started can be compared.

If a store stops listing a product, Home Assistant shows it in **Settings, Repairs**. There you choose to stop following it at that store (it stays at the list's other stores) or to keep checking every day in case it comes back. Its last known price stays on show.

Action: `new_world.check_prices` looks up every list's prices straight away.

Automation example:

```yaml
triggers:
  - trigger: template
    value_template: "{{ state_attr('sensor.watch_list_weekly_basics_blue_milk_2l_greymouth', 'lowest_in_31_days') }}"
actions:
  - action: notify.mobile_app_phone
    data:
      message: "Milk is at its lowest price in a month at Greymouth"
```

How it works, and what isn't checked yet:

- It asks New World's website for prices the way the site does for a visitor who isn't signed in. If New World won't let a visitor in, the tracker borrows the sign-in of an account added here.
- Prices are per store. New World has no island-wide price, so compare stores by adding them to a list.
- How specials arrive was also taken from those tools. If a deal shows wrongly, the "Download diagnostics" file and the sensor's attributes help work out why.
- The price on a shop's line is taken to be for the whole line (for example 2 milk), so "paid each" is that divided by the quantity. This hasn't been checked against a real receipt yet.
- Product pictures in the search results depend on Home Assistant showing pictures in a form's text. If they don't show, the name, size and price still do.
- It checks once a day, one request per store for up to 40 products, a couple of seconds apart. Restarting Home Assistant doesn't trigger an extra check.

## Dashboard cards (new in 0.4.0)

The integration comes with its own cards, so you can build your own dashboards. Edit a dashboard, choose **Add card** and search for **New World**. Nothing else needs installing: the cards load with the integration (if a card shows as "custom element doesn't exist" straight after updating, refresh the browser).

![The New World cards](docs/cards-mockup.png)

*The cards drawn with sample data.*

| Card | What it shows | Options |
| --- | --- | --- |
| `custom:new-world-product-card` | One product: picture, name, size, what you pay with the shelf price crossed out when it's on special, the deal, 31-day low, average and high, and a graph of what you pay against the shelf price over 31, 90 or 365 days. | `product` (pick it in the card editor), `picker: false` to hide the product chooser on the card, `days` |
| `custom:new-world-search-card` | Search New World, or paste a product link, and press **+ Track** to add it to a watch list. | `list_id` |
| `custom:new-world-prices-card` | Every tracked product's price, with deals and 31-day lows marked. Tap one for its history. | `list_id`, `store_id`, `sort: name / price / deals` |
| `custom:new-world-specials-card` | Tracked products on special right now, with what you save. | `list_id`, `store_id` |
| `custom:new-world-basket-card` | What your watch list costs at each of its stores, counting only things every store sells. | `list_id` |
| `custom:new-world-summary-card` | Spent and saved, per person, over a number of days. "Saved" compares what you paid for tracked products with their 31-day average. | `days` (30) |
| `custom:new-world-last-shop-card` | Each person's latest shop and its items. | |

The cards update by themselves when prices are checked or a new shop comes in.

Good to know:

- The cards have been tried in a stand-in page, not yet inside a real Home Assistant dashboard. Please say if one looks wrong.
- The shelf-price line on the graph starts from 0.4.0; before that, only what you pay was kept.
- "Saved" only counts tracked products bought after tracking started.

## Install

**With HACS:** in HACS open the three dots, choose **Custom repositories**, paste this repository's address, pick **Integration** and add it. Then find **New World shopping (unofficial)** in HACS, download it and restart Home Assistant.

**By hand:** copy the `custom_components/new_world` folder into the `custom_components` folder inside your Home Assistant `config` folder, then restart Home Assistant.

The integration's icon shows on Home Assistant 2026.3 or newer. The icon is a plain basket; it is not New World's logo.

## Set up an account

You don't choose a store: every shop made with your Club+ card is found.

In Home Assistant go to **Settings, Devices and services, Add integration** and search for **New World**. Pick how to sign in:

**With your Club+ email and password (recommended).** Give the account a name, the date to start from, and the email and password you use at newworld.co.nz. Home Assistant signs in the way the website does: it asks Club+ (the login New World, PAK'nSAVE and Four Square share) to check the password, and New World then starts a session. When New World ends that session, Home Assistant signs in again by itself. If Club+ asks for a verification code, the form asks you for it.

How the password is treated:

- It is stored in Home Assistant's own storage, like other integrations' passwords, and sent only to Club+.
- It is sent when you press Submit, and after that only when Club+ has forgotten the sign-in altogether. Left alone, it is never sent more than once in 30 minutes, and not for 3 hours after Club+ says "too many attempts".
- If Club+ ever says the password is wrong, or wants a code, Home Assistant stops and asks you. It does not try again by itself.
- If Club+ or New World puts up a "prove you're a human" check, the integration says so and stops. It does not try to get round it.

**With a sign-in line copied from your browser.** The fallback if the password way doesn't work for you. You need a computer with Chrome or Edge, and New World ends this kind of sign-in after a while, so you will be asked for a new line now and then. The form lists the steps: sign in at newworld.co.nz in a private window, press **F12**, open **Network**, filter for `get-current-user`, press **F5**, and copy the **Cookie** value from the request's headers (or use **Copy as cURL (bash)** on that line). Then close the private window without logging out. Treat the line like a password: paste it only into Home Assistant.

Either way, the form signs in, lists your shops and opens one before it saves. If something fails it says which step and why, in a line you can pass on. That line never contains your password or a sign-in.

To add another person, add the integration again with their details.

## Changing things later

**Settings, Devices and services, New World, Configure** lets you change the start date and how often it checks (every 15 minutes unless changed). Moving the date earlier brings in older shops at the next check.

If Home Assistant can no longer sign in, it shows "Sign in again" and says what happened. For an account that uses a browser's sign-in line, one refusal isn't enough for that: it has to be refused three checks in a row over at least 20 minutes. What was already fetched stays on show meanwhile. "Sign in again" is also where you switch an account from a sign-in line to email and password: your shops so far are kept.

The "Shops kept" sensor says how the account signs in, how long the sign-in has lasted, how many times Home Assistant has signed itself in since it started, and the reason for the last problem.

## Good to know

- At most 8 new shops are fetched per check, a second apart, and 200 shops are kept per account.
- A shop whose items won't load is retried on the next two checks, then kept as a summary without items.
- Nothing shown in Home Assistant contains your customer number, email, password or sign-in. Diagnostics leave them out too.
- The password, or the sign-in line, is stored in Home Assistant's own storage, like other integrations' passwords.
- Each account is given a random device id when it is set up, as the Club+ login page gives each browser one. It is kept so that Club+ sees the same "browser" every time.
- New World's own page sends a "fingerprint" of the browser when it signs in. Home Assistant is not a browser, so it sends a fixed code of its own, made from that device id. New World sees one consistent device per account; nothing about your computer or network is collected to make it.
