"""Constants for the New World shopping integration (unofficial)."""

DOMAIN = "new_world"

# Where things live on New World's side. The first two were confirmed from public sources and
# from a real browser session; the order addresses are not known yet, so the setup form asks for
# them. Once they are known, put them here and the form stops asking.
SITE = "https://www.newworld.co.nz"
DEFAULT_TOKEN_URL = SITE + "/api/user/get-current-user"
DEFAULT_LIST_URL = ""
DEFAULT_ORDER_URL = ""

# Product pictures. Built from the number at the front of productId ("5046503-EA-000" -> 5046503).
# This pattern is from memory of the site and has not been checked against a live page.
IMAGE_URL = "https://a.fsimg.co.nz/product/retail/fan/image/400x400/{code}.png"

CONF_NAME = "name"
CONF_SINCE = "since"
CONF_COOKIE = "cookie"
CONF_LIST_URL = "list_url"
CONF_ORDER_URL = "order_url"
CONF_TOKEN_URL = "token_url"
CONF_HOURS = "hours"

DEFAULT_HOURS = 3
MAX_NEW_PER_REFRESH = 8      # be gentle: at most this many shops are fetched in one go
MAX_STORED = 200             # shops kept per account
GIVE_UP_AFTER = 3            # tries at a shop's items before keeping just its summary

EVENT_ORDER = "new_world_order"
SERVICE_GET_ORDERS = "get_orders"
SERVICE_REFRESH = "refresh"

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)
