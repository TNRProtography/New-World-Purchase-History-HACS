"""Constants for the New World shopping integration (unofficial)."""

DOMAIN = "new_world"

# Where things live on New World's side, read from a real signed-in browser session (December 2026).
SITE = "https://www.newworld.co.nz"
API = "https://api-prod.newworld.co.nz"
DEFAULT_TOKEN_URL = SITE + "/api/user/get-current-user"
DEFAULT_LIST_URL = API + "/v1/edge/order/paged?page=1&source=ALL&size=20"
DEFAULT_ORDER_URL = API + "/v1/edge/order/instore?orderId={order_id}"
MAX_PAGES = 5                # how far back through the list one check will go

# Signing in with an email and password goes through Club+, the login New World, PAK'nSAVE and Four Square share.
# These were read from the Club+ login page's own code and a real sign-in (December 2026).
CLUB_SITE = "https://login.clubplus.co.nz"
DEFAULT_CLUB_KEY_URL = CLUB_SITE + "/api/apigee-credentials"      # hands the login page a short-lived pass
DEFAULT_CLUB_API = "https://api-prod.clubplus.co.nz/retail-fsl-online-edge"
DEFAULT_SSO_URL = SITE + "/api/user/login/sso"                    # where New World swaps Club+'s code for a session
CLUB_BANNER = "MNW"          # how Club+ names New World
CLUB_CHANNEL = "WEB"
PASSWORD_EVERY_MINUTES = 30  # unattended, the password is never sent more often than this
PASSWORD_HOLD_MINUTES = 180  # ...and not at all for this long after Club+ says "too many attempts"

# Product pictures. Built from the number at the front of productId ("5046503-EA-000" -> 5046503).
# This pattern is from memory of the site and has not been checked against a live page.
IMAGE_URL = "https://a.fsimg.co.nz/product/retail/fan/image/400x400/{code}.png"

CONF_NAME = "name"
CONF_SINCE = "since"
CONF_COOKIE = "cookie"
CONF_EMAIL = "email"
CONF_PASSWORD = "password"
CONF_DEVICE = "device_id"   # a random id made once per account, as the login page makes one per browser
CONF_CLUB = "club"          # the Club+ sign-in as it stood when the form was filled in
CONF_CODE = "code"
CONF_LIST_URL = "list_url"
CONF_ORDER_URL = "order_url"
CONF_TOKEN_URL = "token_url"
CONF_HOURS = "hours"        # the old setting, still read if it's the only one saved
CONF_MINUTES = "minutes"

DEFAULT_MINUTES = 15
MIN_MINUTES = 15
MAX_NEW_PER_REFRESH = 8      # be gentle: at most this many shops are fetched in one go
MAX_STORED = 200             # shops kept per account
GIVE_UP_AFTER = 3            # tries at a shop's items before keeping just its summary
REFUSALS_BEFORE_ASKING = 3   # refusals in a row before the saved sign-in is given up on...
REFUSED_FOR_MINUTES = 20     # ...and they must also span this long, so one bad moment doesn't throw it away

EVENT_ORDER = "new_world_order"
SERVICE_GET_ORDERS = "get_orders"
SERVICE_REFRESH = "refresh"

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

# ---- Price tracker
# A second kind of entry, made with "Add service": it follows prices of chosen products at chosen stores.
# Its requests were read from open-source tools that use New World's site (2026) and have not yet been
# checked from Home Assistant against the real site.
CONF_KIND = "kind"
KIND_PRICES = "prices"
PRICE_TRACKER_ID = "price_tracker"
CONF_LISTS = "lists"
GUEST_TOKEN_URL = SITE + "/api/user/get-current-user"
STORES_URL = API + "/v1/edge/store"
PRODUCTS_URL = API + "/v1/edge/search/paginated/products"
PRODUCT_PAGE = SITE + "/shop/product/{slug}"
PRICE_CHECK_HOURS = 24        # prices are looked up once a day
PRICE_RETRY_MINUTES = 60      # ...and an hour later if a check didn't work
PRICE_BATCH = 40              # products asked about in one request
PRICE_PAUSE_SECONDS = 2.0     # between requests, to be gentle
STATS_DAYS = 31               # the window for lowest, highest and average
HISTORY_DAYS = 400            # daily prices kept by the integration itself
STORES_REFRESH_DAYS = 7
SEARCH_RESULTS = 15
SERVICE_CHECK_PRICES = "check_prices"

# the dashboard cards, served by Home Assistant and loaded by every dashboard
CARDS_FILE = "new-world-cards.js"
CARDS_URL = "/new_world/" + CARDS_FILE
