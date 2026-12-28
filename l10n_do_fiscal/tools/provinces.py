# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

# DGII Table III 6-digit province codes mapped from Odoo base.state_DO_* XML IDs.
STATE_XMLID_TO_PROVINCE_CODE = {f"base.state_DO_{index:02d}": f"{index:02d}0000" for index in range(1, 33)}

# Fallback mapping by Odoo's res.country.state code for Dominican provinces.
STATE_CODE_TO_PROVINCE_CODE = {
    "DN": "010000",
    "AZU": "020000",
    "BAH": "030000",
    "BAR": "040000",
    "DAJ": "050000",
    "DUA": "060000",
    "ELP": "070000",
    "ELS": "080000",
    "ESP": "090000",
    "IND": "100000",
    "LA": "110000",
    "LR": "120000",
    "LV": "130000",
    "MTS": "140000",
    "MC": "150000",
    "PED": "160000",
    "PER": "170000",
    "PP": "180000",
    "HEM": "190000",
    "SAM": "200000",
    "SC": "210000",
    "SJ": "220000",
    "SPM": "230000",
    "SRA": "240000",
    "STGO": "250000",
    "SRO": "260000",
    "VAL": "270000",
    "MON": "280000",
    "MP": "290000",
    "HAM": "300000",
    "SJO": "310000",
    "SD": "320000",
}


def province_code_for_state(state):
    """Return the 6-digit DGII Table III province code for a Dominican ``res.country.state``, or ``""``."""
    if not state or state.country_id.code != "DO":
        return ""
    state.ensure_one()
    xmlid = state.get_external_id().get(state.id)
    if xmlid in STATE_XMLID_TO_PROVINCE_CODE:
        return STATE_XMLID_TO_PROVINCE_CODE[xmlid]
    return STATE_CODE_TO_PROVINCE_CODE.get((state.code or "").upper(), "")
