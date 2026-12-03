# New World shopping for Home Assistant (unofficial)

Brings your own New World shops, online and in store, into Home Assistant: what you bought, how much, when and where. Each person adds their own account, so one Home Assistant can show several people's shops.

**This is not made or supported by New World or Foodstuffs.** It reads your account the way your browser does, through parts of their website that are not meant for other software. It can stop working whenever they change the site, their terms forbid reverse engineering their service, and they can end an account's access for any reason. Using it is your decision.

**Status: version 0.2.1, experimental.** Reading shops has been used against the real site: it has fetched in-store shops with their items and pictures. Signing in with an email and password is new in this version. It was written from the Club+ login page's own code and passes its tests against a stand-in for Club+ and New World, and the Club+ half (the pass, the password and the one-time code) has since worked against the real site. The last step, where New World starts its session, was corrected in 0.2.1 from New World's own page code and **has not yet been confirmed against the real site**.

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
