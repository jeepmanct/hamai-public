#!/usr/bin/env python3
"""Build out the glossary with amateur radio's standard terminology, by topic area. Safe to re-run: terms already covered (by name or acronym) are skipped.

  glossary_seed.py [--pass1-only] [--topic NAME] [--dry]
  glossary_seed.py --clean        remove non-ham entries the daily job picked up from headlines (backs the table up first)
  glossary_seed.py --categorize   give the older entries a topic area

Pass 1: ~45 core terms per topic. Pass 2: ~25 more per topic that pass 1 missed. Sonnet writes the definitions (user-facing, so accuracy matters
more than cost); anything it isn't sure is a real, standard term is told to be left out. Nothing here touches stories.
"""
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import db
import learn
import llm

MODEL = "claude-sonnet-5-5"
HINTS = {
    'Licensing & regulations': 'amateur radio license classes, call sign, call sign prefix, ITU region, band plan, third-party traffic, station identification, Part 97, reciprocal licensing, CEPT, vanity call sign, volunteer examiner, power limits, RF exposure evaluation',
    'Bands & frequencies': 'HF, VHF, UHF, microwave, wavelength, 160m through 6m bands, 2m, 70cm, WARC bands, band edge, sub-band, channel, frequency allocation, simplex, duplex, offset',
    'Propagation & space weather': 'ionosphere, F2 layer, E layer, D-layer absorption, skip zone, sporadic E, tropospheric ducting, grey line, maximum usable frequency, solar flux index, sunspot number, K index, A index, geomagnetic storm, solar cycle, aurora, meteor scatter, moonbounce (EME), NVIS',
    'Antennas & feedlines': 'dipole, vertical, ground plane, Yagi, beam, loop, end-fed half-wave, random wire, inverted V, radials, counterpoise, gain, dBi, dBd, front-to-back ratio, polarization, coax, ladder line, balun, unun, SWR, impedance, antenna tuner, common-mode current, velocity factor',
    'Transceivers & station gear': 'transceiver, HT (handheld), mobile rig, base station, linear amplifier, power supply, receiver sensitivity, selectivity, dynamic range, IF filter, roofing filter, DSP, noise blanker, preamp, attenuator, VFO, memory channels, CAT control',
    'Modes & operating': 'SSB, USB/LSB, AM, FM, CW, RTTY, QSO, CQ, QSL, signal report, RST, Q codes, phonetic alphabet, 59, pileup, split operation, net, net control, rag chew, QRP, QRO, break-in',
    'Digital modes': 'FT8, FT4, WSJT-X, JS8Call, PSK31, RTTY, Olivia, packet radio, APRS, Winlink, VARA, sound card interface, waterfall, decode, SNR in digital modes, time synchronisation',
    'Digital voice & repeaters': 'repeater, CTCSS tone, DCS, offset, DMR, talkgroup, color code, codeplug, D-STAR, System Fusion (C4FM), hotspot, reflector, linking, EchoLink, AllStar, IRLP',
    'DX & contesting': 'DX, DXCC, DX cluster, DXpedition, entity, most wanted list, pileup etiquette, contest exchange, serial number, run vs search and pounce, multiplier, log submission, Reverse Beacon Network, spotting',
    'Awards & logging': 'logbook, LoTW, QRZ logbook, eQSL, ADIF, Cabrillo, WAS, WAC, IOTA, grid square, Maidenhead locator, VUCC, award endorsement, QSL bureau',
    'Portable & outdoor operating': 'POTA, SOTA, WWFF, field day, activator, hunter, chaser, summit, portable antenna, battery power, LiFePO4, QRP portable, park reference',
    'Emergency communications': 'ARES, RACES, SKYWARN, ICS (incident command system), served agency, traffic handling, NTS, radiogram, net operations, go-kit, Winlink in emcomm, emergency power',
    'Satellites & space': 'amateur satellite, AMSAT, linear transponder, FM satellite, Doppler shift, pass prediction, uplink, downlink, cubesat, ARISS (ISS contacts), SSTV from ISS, QO-100',
    'Electronics & theory': "Ohm's law, impedance, reactance, resonance, LC circuit, decibel, S-meter, RF power, PEP, harmonic, intermodulation, filter, oscillator, mixer, superheterodyne, direct conversion, SDR",
    'Interference & noise': 'RFI, QRM, QRN, QSB, noise floor, common-mode choke, ferrite, grounding and bonding, harmonics, splatter, key clicks, power-line noise, switching-supply noise',
    'Homebrew & kits': 'homebrew, kit building, QRP kit, toroid winding, soldering, test equipment, antenna analyzer, NanoVNA, dummy load, oscilloscope, signal generator',
    'Software-defined radio': 'SDR, RTL-SDR, waterfall display, panadapter, I/Q, sample rate, decimation, WebSDR, KiwiSDR, OpenWebRX, GNU Radio',
    'Morse code (CW)': 'CW, straight key, paddle, iambic keyer, words per minute, Farnsworth spacing, prosigns, CW abbreviations, head copy, QRS, QRQ',
    'Clubs & community': 'radio club, hamfest, Elmer (mentor), license class, ARRL, RSGB, IARU, national society, special event station, club call sign, Field Day',
    'Station safety': 'RF exposure, grounding, lightning protection, tower safety, electrical safety, fusing, antenna clearance from power lines',
}
assert set(HINTS) == set(learn.GLOSS_TOPICS), "topic lists out of sync"

SYSTEM = ("You write entries for a glossary of amateur radio terminology for a newcomer who is learning the hobby. Rules: "
          "(1) Only include terms that are established, standard vocabulary in amateur radio. If you are not confident a term is real and commonly used, leave it out; never invent terms. "
          "(2) Each definition is plain English, 1-2 sentences, at most 300 characters, accurate and timeless: no dates, version numbers, benchmark scores, prices, or claims about a specific company's product. "
          "(3) Name each term the way people usually write it. For acronyms write 'ACRONYM (expansion)', for example 'SWR (standing wave ratio)'; for ordinary concepts just the name, with only the first letter capitalised, for example 'Ground plane'. "
          "(4) Do not include company or model names, and do not include general business, finance, politics or unrelated software terms. "
          'Reply with ONLY a JSON array of {"term": "...", "definition": "..."}.')


def ask_topic(topic, n, known, second_pass):
    more = "More terms for this topic that an earlier pass missed. " if second_pass else ""
    user = (f"Topic area: {topic}\nTerms to consider (not exhaustive): {HINTS[topic]}\n{more}"
            f"List up to {n} important terms for this topic. Do NOT repeat any of these terms already covered:\n{'; '.join(sorted(known))[:9000]}")
    for attempt in range(3):
        try:
            arr, _ = llm.ask_json(SYSTEM, user, max_tokens=7000, model=MODEL, purpose="glossary-seed", effort="low")
            return [x for x in arr if isinstance(x, dict)]
        except Exception as ex:
            print(f"  {topic}: retry {attempt + 1} ({type(ex).__name__})", file=sys.stderr)
    return []


def run_pass(con, topics, n, second_pass):
    known = [r[0] for r in con.execute("SELECT term FROM glossary")]
    con.commit()
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda t: (t, ask_topic(t, n, known, second_pass)), topics))
    total = 0
    for topic, arr in results:
        added = learn._add_terms(con, arr, category=topic)
        total += added
        print(f"  {topic:34} asked {len(arr):3}  added {added:3}")
    return total


def clean(con):
    junk = {"example domain", "placeholder page", "midterm elections", "quarterly revenue", "operating loss", "ipo", "ipo (initial public offering)",
            "s-1", "chief technology officer (cto)", "growth flattening", "local privilege escalation (lpe)", "zero-knowledge proof", "zksnark"}
    rows = [dict(r) for r in con.execute("SELECT * FROM glossary")]
    json.dump(rows, open(db.ROOT / "glossary.json.bak-clean", "w"), indent=1)
    gone = [r["term"] for r in rows if r["term"].lower() in junk]
    for t in gone:
        con.execute("DELETE FROM glossary WHERE term=?", (t,))
    con.commit()
    print(f"removed {len(gone)} non-ham entries (backup: glossary.json.bak-clean): {', '.join(gone)}")


def categorize(con):
    rows = [r[0] for r in con.execute("SELECT term FROM glossary WHERE category=''")]
    if not rows:
        print("nothing to categorize")
        return
    con.commit()
    arr, _ = llm.ask_json("Assign each glossary term to exactly one topic area from this list: " + json.dumps(learn.GLOSS_TOPICS) +
                          '. Reply with ONLY a JSON array of {"term": ..., "category": ...} covering every term, copying each term exactly.',
                          "\n".join(rows), max_tokens=6000, purpose="glossary-seed", effort="low")
    n = 0
    for o in arr:
        if o.get("category") in learn.GLOSS_TOPICS:
            n += con.execute("UPDATE glossary SET category=? WHERE term=? AND category=''", (o["category"], o.get("term", ""))).rowcount
    con.commit()
    print(f"categorized {n} of {len(rows)} older entries")


def main():
    con = db.connect()
    if "--clean" in sys.argv:
        return clean(con)
    if "--categorize" in sys.argv:
        return categorize(con)
    topics = [sys.argv[sys.argv.index("--topic") + 1]] if "--topic" in sys.argv else list(learn.GLOSS_TOPICS)
    if "--dry" in sys.argv:
        print(f"would run {len(topics)} topics x {1 if '--pass1-only' in sys.argv else 2} passes")
        return
    before = con.execute("SELECT count(*) FROM glossary").fetchone()[0]
    print("pass 1")
    run_pass(con, topics, 45, False)
    if "--pass1-only" not in sys.argv:
        print("pass 2")
        run_pass(con, topics, 25, True)
    after = con.execute("SELECT count(*) FROM glossary").fetchone()[0]
    print(f"glossary: {before} -> {after} terms")


if __name__ == "__main__":
    main()
