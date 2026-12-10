"""Where this station is, read from config.toml. Nothing here is required: with no settings the CT-only and area-only
features are simply off, and distances are measured from ARRL headquarters in Newington, CT."""
import tomllib

import db

DEFAULT_HOME = (41.7147, -72.7272)   # W1AW
STATE_NAMES = dict(zip(
    "AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY".split(),
    "Alabama,Alaska,Arizona,Arkansas,California,Colorado,Connecticut,Delaware,Florida,Georgia,Hawaii,Idaho,Illinois,Indiana,Iowa,Kansas,Kentucky,"
    "Louisiana,Maine,Maryland,Massachusetts,Michigan,Minnesota,Mississippi,Missouri,Montana,Nebraska,Nevada,New Hampshire,New Jersey,New Mexico,"
    "New York,North Carolina,North Dakota,Ohio,Oklahoma,Oregon,Pennsylvania,Rhode Island,South Carolina,South Dakota,Tennessee,Texas,Utah,Vermont,"
    "Virginia,Washington,West Virginia,Wisconsin,Wyoming".split(",")))


def cfg():
    try:
        return tomllib.load(open(db.ROOT / "config.toml", "rb"))
    except (OSError, tomllib.TOMLDecodeError):
        return {}


_C = cfg()
OWNER = str(_C.get("owner_name", "")).strip()
STATE = str(_C.get("home_state", "")).strip().upper()
STATE_NAME = STATE_NAMES.get(STATE, "")
AREA = str(_C.get("area_name", "")).strip() or STATE_NAME or "your area"
NEAR_STATES = {s.upper() for s in _C.get("near_states", [])} | ({STATE} if STATE else set())
NEAR_STATE_NAMES = sorted(STATE_NAMES[s] for s in NEAR_STATES if s in STATE_NAMES)
NWS_ZONE = str(_C.get("nws_zone", "")).strip().upper()
LOCAL_WORDS = [str(w) for w in _C.get("local_words", [])] or ([STATE_NAME] if STATE_NAME else [])
try:
    HOME = (float(_C["qth_lat"]), float(_C["qth_lon"]))
except (KeyError, TypeError, ValueError):
    HOME = DEFAULT_HOME
