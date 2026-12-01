"""Generate docs/TIMELINE.md with real clock times for any hackathon length.

  python3 scripts/timeline.py --start "2026-12-01 10:00" --end "2026-12-01 16:00" --pitch 3
  python3 scripts/timeline.py --hours 6            # start = now
  python3 scripts/timeline.py --start "2026-12-05 18:00" --end "2026-12-07 12:00" --pitch 5 --no-interviews

Milestones scale with the length but are clamped: a 5 h hack still gets 45 min of freeze,
a 48 h hack doesn't wait 6 h before freezing.
"""
import argparse
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# (key, anchor, fraction of total, min minutes, max minutes, milestone, gate / what must be true)
MILESTONES = [
    ("understand", "start", 0.04, 20, 60, "Brief read, BRIEF.md corrected, roles set, slots booked",
     "Everyone states the problem, the 3 scoring factors and the deadline without looking"),
    ("choose", "start", 0.07, 35, 90, "Direction chosen, pitch line + demo moment + money number written",
     "NOT DOING list has 5+ items; every task has an owner and is under 2 h"),
    ("slice", "start", 0.25, 60, 360, "Thin slice LIVE: data in, agent acts, UI shows it, deployed",
     "A stranger opens the URL, clicks once, sees an agent do real work. If not: cut scope now"),
    ("deep", "end", 0.35, 100, 600, "Wow moment works: the finding, the autonomous action, the 1-click decision",
     "Demo path runs end to end 3 times in a row on the deployed URL"),
    ("story", "end", 0.30, 80, 480, "Story lock: /pitch, deck starts, backup screenshots taken",
     "One full timed run-through of pitch + live demo"),
    ("freeze", "end", 0.125, 45, 180, "FEATURE FREEZE: only demo-path bug fixes from here",
     "Nobody merges a feature after this time"),
    ("video", "end", 0.11, 40, 165, "Demo video recorded and uploaded", "Video under the length limit, link works"),
    ("qa", "end", 0.10, 35, 150, "/judge-qa done, false or unsourced claims fixed", "Every likely question has an owner"),
    ("ship", "end", 0.08, 30, 120, "/ship-check all PASS, README final", "All hand-in items PASS"),
    ("submit", "end", 0.04, 15, 60, "SUBMIT (never at the deadline)", "Every submitted link opened from a phone"),
]


NIGHT = (1, 7)  # milestones never land between 01:00 and 07:00 on overnight hacks


def awake_clock(start, end, skip_night):
    """List of clock minutes the team is awake for milestone purposes."""
    mins, t = [], start
    while t < end:
        if not (skip_night and NIGHT[0] <= t.hour < NIGHT[1]):
            mins.append(t)
        t += timedelta(minutes=1)
    return mins


def at(clock, anchor, frac, lo, hi):
    total = len(clock)
    minutes = int(max(lo, min(hi, frac * total)))
    minutes = min(minutes, total - 1)
    return clock[minutes] if anchor == "start" else clock[total - 1 - minutes]


def fmt(t, start):
    t = t.replace(second=0) + timedelta(minutes=(-(t.minute % 5)) if t.minute % 5 < 3 else 5 - t.minute % 5)
    return t.strftime("%a %H:%M") if t.date() != start.date() else t.strftime("%H:%M")


def build(start, end, pitch_min, interviews, sleep):
    hours = (end - start).total_seconds() / 3600
    if hours < 2:
        raise SystemExit("Under 2 h: skip the kit, build one screen and pitch.")
    overnight = hours > 14 and any(NIGHT[0] <= (start + timedelta(hours=h)).hour < NIGHT[1]
                                   for h in range(int(hours) + 1))
    clock = awake_clock(start, end, overnight)
    times = {k: at(clock, a, f, lo, hi) for k, a, f, lo, hi, *_ in MILESTONES}
    # keep order monotonic if clamps collide on very short hacks
    keys = [m[0] for m in MILESTONES]
    for prev, cur in zip(keys, keys[1:]):
        if times[cur] <= times[prev]:
            times[cur] = times[prev] + timedelta(minutes=5)
    status_every = int(max(45, min(180, len(clock) / 8)))
    profile = "sprint" if hours <= 8 else "standard" if hours <= 30 else "marathon"

    out = [f"# Timeline ({profile}: {hours:.1f} h, pitch {pitch_min} min)",
           f"Start **{start:%a %d %b %H:%M}** · Deadline **{end:%a %d %b %H:%M}** · "
           f"`/status` every **{status_every} min**", "",
           "| Time | Milestone | Gate: must be true |", "|---|---|---|"]
    for k, _, _, _, _, what, gate in MILESTONES:
        out.append(f"| **{fmt(times[k], start)}** | {what} | {gate} |")
    out += ["", "## Status checks"]
    checks = [fmt(clock[i], start) for i in range(status_every, len(clock), status_every)
              if clock[i] < times["freeze"]]
    out.append(", ".join(checks) or "none")

    out += ["", "## Rules for this length"]
    if profile == "sprint":
        out += ["- No interviews unless mentors walk past: ask 1 question each, log with `/log interview`." if not interviews
                else "- Interviews: max 1 per person, 5 min, before the thin-slice gate.",
                "- 3 builders, 1 product+pitch, 1 floater (data / deploy / video). Nobody owns only design.",
                "- One screen. No orchestrator unless the brief rewards multi-agent; use the `general` role.",
                "- Deck = 4 slides + live demo. Product lead builds it in parallel from the start of the story phase.",
                "- Skip `/polish` if behind; skip the video if the organisers don't require one."]
    elif profile == "standard":
        out += ["- Interviews in the first third; one quote must change the product." if interviews
                else "- No interviews: get customer signal from mentors and the sponsor booth.",
                "- Deck = 6 slides + backups. Designer joins the deck at story lock."]
    else:
        out += ["- Day 1 ends with the thin slice live and all interviews done.",
                "- Day 2 morning: deepen only what the demo shows. Re-run `/scope` once with what you learned.",
                "- Two full rehearsals: one at story lock, one after submission."]
    if sleep and overnight:
        out += ["- Sleep in shifts: presenter + product lead sleep 01:00–07:00; builders two 4 h shifts. "
                "No milestone is scheduled 01:00–07:00. Push before sleeping; leave a /log note for the next shift."]
    if hours < 4:
        out += ["- Under 4 h: deploy only if required; otherwise demo from localhost (tunnel as backup). "
                "Pitch slides are made from the first status check onward."]

    out += ["", f"## Pitch ({pitch_min} min)", "| Time | Slide | Content |", "|---|---|---|"]
    beats = [(0.06, "Title", "What it does, for whom. One line."),
             (0.11, "Problem", "The pain in the customer's words: a real quote, real name."),
             (0.08, "The truth", "The one surprising number you found."),
             (0.50, "Live demo", "Reads → finds → acts → human approves in one click. Narrate outcomes."),
             (0.15, "Business", "Conservative money number, price, who else pays."),
             (0.10, "Close", "Why now, why you, one memorable line.")]
    sec = 0
    for frac, slide, what in beats:
        dur = frac * pitch_min * 60
        out.append(f"| {int(sec // 60)}:{int(sec % 60):02d}–{int((sec + dur) // 60)}:{int((sec + dur) % 60):02d} "
                   f"| {slide} | {what} |")
        sec += dur
    out.append("| after | Backups | Architecture, safety rules, findings with sources, tech depth, team. |")
    return "\n".join(out) + "\n"


def parse(s):
    return datetime.strptime(s, "%Y-%m-%d %H:%M")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--start", help='"YYYY-MM-DD HH:MM" (default: now)')
    p.add_argument("--end", help='"YYYY-MM-DD HH:MM" submission deadline')
    p.add_argument("--hours", type=float, help="length, if --end not given")
    p.add_argument("--pitch", type=float, default=3, help="pitch minutes on stage (default 3)")
    p.add_argument("--no-interviews", action="store_true")
    p.add_argument("--no-sleep", action="store_true")
    p.add_argument("--out", default=str(ROOT / "docs" / "TIMELINE.md"))
    a = p.parse_args()
    start = parse(a.start) if a.start else datetime.now().replace(second=0, microsecond=0)
    if a.end:
        end = parse(a.end)
    elif a.hours:
        end = start + timedelta(hours=a.hours)
    else:
        raise SystemExit("Give --end or --hours.")
    text = build(start, end, a.pitch, not a.no_interviews, not a.no_sleep)
    Path(a.out).write_text(text, encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    print(text)
