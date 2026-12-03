# New World shopping for Home Assistant (unofficial)

Brings your own New World shops, online and in store, into Home Assistant: what you bought, how much, when and where. Each person adds their own account, so one Home Assistant can show several people's shops.

**This is not made or supported by New World or Foodstuffs.** It reads your account the way your browser does, through parts of their website that are not meant for other software. It can stop working whenever they change the site, their terms forbid reverse engineering their service, and they can end an account's access for any reason. Using it is your decision.

**Status: version 0.1.2, experimental.** Tested inside Home Assistant against a pretend New World that copies the real addresses and answers seen in a signed-in browser. A full sign-in and fetch against the real site has not been confirmed yet.

## What you get

For each account:

| Entity | What it shows |
| --- | --- |
| Last shop | Date and time of the latest shop. Attributes: store, total, source (in store or online), number of items, and the items. |
| Shops kept | How many shops are stored, plus a short list of the latest 20 and any problem from the last check. |
| Spent in 30 days | Total of the shops in the last 30 days, in NZD. |

Each item keeps: name, brand, quantity, unit (each or kg), price, category and all categories, barcode, product id and a picture address. Weighed items arrive from New World in grams and are shown in kilograms.

Not kept, because New World's data doesn't include it: the cashier.

Unconfirmed: the picture address is built from the product number using a pattern that hasn't been checked on a live page. Online orders are listed with their date, store and total, but their items are not fetched yet.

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

## Install

**With HACS:** in HACS open the three dots, choose **Custom repositories**, paste this repository's address, pick **Integration** and add it. Then find **New World shopping (unofficial)** in HACS, download it and restart Home Assistant.

**By hand:** copy the `custom_components/new_world` folder into the `custom_components` folder inside your Home Assistant `config` folder, then restart Home Assistant.

The integration's icon shows on Home Assistant 2026.3 or newer. The icon is a plain basket; it is not New World's logo.

## Set up an account

You need a computer with Chrome or Edge. You don't choose a store: every shop made with your Club+ card is found.

In Home Assistant go to **Settings, Devices and services, Add integration** and search for **New World**. The form asks for three things: a name for the account, the date to start from, and a sign-in line from your browser. The form itself lists these steps for the sign-in line:

1. Go to newworld.co.nz and sign in.
2. Press **F12**, then click the **Network** tab.
3. In the **Filter** box type `get-current-user`, then press **F5**.
4. Click the `get-current-user` line, then the **Headers** tab.
5. Scroll down to **Request Headers** and find **Cookie**.
6. Right-click its value, choose **Copy value**, and paste it into the form.

Shortcut for steps 4 to 6: right-click the `get-current-user` line, choose **Copy**, then **Copy as cURL (bash)**, and paste that. Only the sign-in line is taken from it.

Treat the sign-in line like a password: paste it only into Home Assistant.

The form signs in, lists your shops and opens one before it saves. If something fails it says which step and why, in a line you can pass on.

To add another person, sign in as them in the browser and add the integration again.

## Changing things later

**Settings, Devices and services, New World, Configure** lets you change the start date and how often it checks (every 3 hours unless changed). Moving the date earlier brings in older shops at the next check.

If New World stops accepting the saved sign-in, Home Assistant shows "Sign in again" and asks for a fresh sign-in line.

## Good to know

- At most 8 new shops are fetched per check, a second apart, and 200 shops are kept per account.
- A shop whose items won't load is retried on the next two checks, then kept as a summary without items.
- Nothing shown in Home Assistant contains your customer number or the sign-in line. Diagnostics leave them out too.
- The sign-in line is stored in Home Assistant's own storage, like other integrations' passwords.
