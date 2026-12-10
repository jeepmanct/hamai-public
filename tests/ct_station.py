"""A fixed example station (Connecticut) for the tests that depend on location, so they pass whatever config.toml says."""
import re
from zoneinfo import ZoneInfo
from unittest import mock

ZIPS = {"06614", "06615", "06851"}
STATES = {"CT", "NY", "MA", "RI", "NJ", "NH", "VT"}
NAMES = "Connecticut|New York|Massachusetts|Rhode Island|New Jersey|New Hampshire|Vermont"


def patches():
    import dailyplus
    import licensees
    import onair
    import region
    import newsletter
    eastern = ZoneInfo("America/New_York")
    return [mock.patch.object(region, "TZ", eastern), mock.patch.object(region, "TZ_LABEL", "ET"),
            mock.patch.object(dailyplus, "LOCAL", eastern), mock.patch.object(newsletter, "TZ", eastern),
            mock.patch.object(region, "STATE", "CT"), mock.patch.object(region, "AREA", "Anytown"),
            mock.patch.object(region, "LOCAL_WORDS", ["connecticut"]), mock.patch.object(licensees, "zips", lambda: ZIPS),
            mock.patch.object(licensees, "ZIPS", sorted(ZIPS)), mock.patch.object(licensees, "HOME_ZIPS", {"06614", "06615"}),
            mock.patch.object(onair, "HOME_STATES", STATES), mock.patch.object(onair, "NEAR_NAMES", re.compile(rf"\b({NAMES})\b", re.I)),
            mock.patch.object(onair, "HOME_PARTY", re.compile(rf"\b({NAMES}|New England) QSO Party\b", re.I))]


def use(case):
    for p in patches():
        p.start()
        case.addCleanup(p.stop)
