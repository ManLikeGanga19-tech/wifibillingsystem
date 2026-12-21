"""Point-to-point radio link planning: the numbers a technician needs before climbing a mast.

Pure functions, no database: given two tower coordinates and the radios on each end, work out
how far apart they are, which way each dish must point, what signal to expect, how much space
the beam needs clear of trees and roofs, and roughly what it will carry.

Everything here is a PLANNING ESTIMATE from free-space physics and typical datasheet figures.
It assumes clear line of sight — we have no terrain data, so the Fresnel clearance is reported
for the technician to check by eye. The measured signal the tech reads off the radio after
alignment is the ground truth; compare_measured() flags a link that falls well short of plan
(misaligned, obstructed, or wrong channel).
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass

EARTH_RADIUS_KM = 6371.0088
#: Effective earth radius factor for radio (standard atmosphere refraction).
K_FACTOR = 4 / 3

#: Radios ISPs actually hang on masts. Gain is the integrated dish/antenna gain; max_tx is the
#: radio's conducted power ceiling. "other" leaves both for the ISP to type in.
RADIO_PRESETS: dict[str, dict] = {
    "litebeam_5ac_gen2": {"label": "Ubiquiti LiteBeam 5AC Gen2", "gain_dbi": 23, "max_tx_dbm": 25,
                          "streams": 2},
    "litebeam_5ac_lr": {"label": "Ubiquiti LiteBeam 5AC LR", "gain_dbi": 26, "max_tx_dbm": 25,
                        "streams": 2},
    "powerbeam_5ac_gen2": {"label": "Ubiquiti PowerBeam 5AC Gen2", "gain_dbi": 25,
                           "max_tx_dbm": 25, "streams": 2},
    "nanobeam_5ac_gen2": {"label": "Ubiquiti NanoBeam 5AC Gen2", "gain_dbi": 19,
                          "max_tx_dbm": 25, "streams": 2},
    "other": {"label": "Other radio", "gain_dbi": None, "max_tx_dbm": 30, "streams": 2},
}

#: Typical airMAX ac receive sensitivity (dBm) per MCS at 20 MHz. Wider channels collect more
#: noise: -3 dB at 40 MHz, -6 dB at 80 MHz.
SENSITIVITY_20MHZ = [-96, -95, -92, -90, -86, -83, -77, -74, -69, -65]
#: 802.11ac PHY rate per spatial stream at 20 MHz (Mbps), MCS0..MCS9.
PHY_PER_STREAM_20MHZ = [6.5, 13, 19.5, 26, 39, 52, 58.5, 65, 78, 86.7]
WIDTH_FACTOR = {20: 1.0, 40: 2.077, 80: 4.5}
WIDTH_NOISE_PENALTY = {20: 0, 40: 3, 80: 6}
#: airMAX TDMA overhead: real TCP throughput is roughly this share of the PHY rate.
THROUGHPUT_EFFICIENCY = 0.6
#: Headroom kept below the MCS we expect to run at, for fading and interference.
DESIGN_MARGIN_DB = 10


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(a))


def bearing_deg(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Compass bearing (0 = north, clockwise) to aim from point 1 at point 2."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lng2 - lng1)
    x = math.sin(dl) * math.cos(p2)
    y = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(x, y)) + 360) % 360


def fspl_db(distance_km: float, freq_mhz: float) -> float:
    """Free-space path loss."""
    return 20 * math.log10(max(distance_km, 0.001)) + 20 * math.log10(freq_mhz) + 32.44


def fresnel_radius_m(distance_km: float, freq_mhz: float) -> float:
    """Radius of the first Fresnel zone at the midpoint (its fattest)."""
    return 8.657 * math.sqrt(max(distance_km, 0) / (freq_mhz / 1000))


def earth_bulge_m(distance_km: float) -> float:
    """How far the earth rises into the path at the midpoint (k = 4/3)."""
    return distance_km**2 * 1000 / (8 * K_FACTOR * EARTH_RADIUS_KM)


def sensitivity(mcs: int, width_mhz: int) -> float:
    return SENSITIVITY_20MHZ[mcs] + WIDTH_NOISE_PENALTY.get(width_mhz, 0)


def verdict(rssi: float) -> tuple[str, str]:
    """(key, advice) for an expected or measured signal level."""
    if rssi > -40:
        return (
            "too_strong",
            "Signal too hot: turn TX power down so the receivers aren't overloaded.",
        )
    if rssi >= -65:
        return "excellent", "Strong, stable link."
    if rssi >= -72:
        return "good", "Workable; expect lower peak speeds."
    if rssi >= -80:
        return (
            "marginal",
            "Marginal: raise the radios, use a narrower channel, or a higher-gain dish.",
        )
    return "poor", "Not viable as planned: check line of sight, distance, or use bigger dishes."


@dataclass
class LinkBudget:
    distance_km: float
    azimuth_a_to_b: float
    azimuth_b_to_a: float
    fspl_db: float
    expected_signal_dbm: float
    fade_margin_db: float
    design_mcs: int | None
    est_phy_mbps: float
    est_throughput_mbps: float
    fresnel_radius_m: float
    clearance_needed_m: float
    earth_bulge_m: float
    verdict: str
    advice: str

    def as_dict(self) -> dict:
        return {k: (round(v, 1) if isinstance(v, float) else v) for k, v in asdict(self).items()}


def budget(
    *,
    a_lat: float, a_lng: float, b_lat: float, b_lng: float,
    freq_mhz: float, width_mhz: int, tx_power_dbm: float,
    a_gain_dbi: float, b_gain_dbi: float, streams: int = 2, misc_loss_db: float = 0.0,
) -> LinkBudget:
    d = haversine_km(a_lat, a_lng, b_lat, b_lng)
    loss = fspl_db(d, freq_mhz)
    rssi = tx_power_dbm + a_gain_dbi + b_gain_dbi - loss - misc_loss_db
    design_mcs = None
    for mcs in range(len(SENSITIVITY_20MHZ) - 1, -1, -1):
        if rssi - sensitivity(mcs, width_mhz) >= DESIGN_MARGIN_DB:
            design_mcs = mcs
            break
    phy = (
        PHY_PER_STREAM_20MHZ[design_mcs] * WIDTH_FACTOR.get(width_mhz, 1.0) * streams
        if design_mcs is not None else 0.0
    )
    fz = fresnel_radius_m(d, freq_mhz)
    bulge = earth_bulge_m(d)
    key, advice = verdict(rssi)
    return LinkBudget(
        distance_km=d,
        azimuth_a_to_b=bearing_deg(a_lat, a_lng, b_lat, b_lng),
        azimuth_b_to_a=bearing_deg(b_lat, b_lng, a_lat, a_lng),
        fspl_db=loss,
        expected_signal_dbm=rssi,
        fade_margin_db=rssi - sensitivity(0, width_mhz),
        design_mcs=design_mcs,
        est_phy_mbps=phy,
        est_throughput_mbps=phy * THROUGHPUT_EFFICIENCY,
        fresnel_radius_m=fz,
        # 60% of the first Fresnel zone must be clear, on top of the earth's bulge.
        clearance_needed_m=0.6 * fz + bulge,
        earth_bulge_m=bulge,
        verdict=key,
        advice=advice,
    )


def compare_measured(expected_dbm: float, measured_dbm: float | None) -> dict | None:
    """How the real link compares with plan. A shortfall over 10 dB is almost never the
    weather: it is aim, an obstruction in the Fresnel zone, or interference."""
    if measured_dbm is None:
        return None
    delta = measured_dbm - expected_dbm
    key, advice = verdict(measured_dbm)
    if delta < -10:
        advice = (
            f"{abs(round(delta))} dB below plan: re-check alignment on both ends, look for trees "
            "or roofs in the path, and try another channel."
        )
        key = "below_plan" if key in ("excellent", "good") else key
    return {"delta_db": round(delta, 1), "verdict": key, "advice": advice}
