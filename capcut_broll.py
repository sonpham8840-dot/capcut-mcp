"""Insert B-roll where the speaker says something, the Vietmap TikTok way: the B-roll goes ON the main track
(the MC clip is cut out for that span, its voice kept on an audio track), muted, filling the frame; a
transition and a Woosh 0.24 s before each MC <-> B-roll cut; B-roll next to B-roll is a straight cut.
Or mode="overlay": the B-roll goes on a video track above the MC (nothing is cut), fading in / out."""

from __future__ import annotations

from typing import Any

import capcut_audio as caud
import capcut_tracking as ctrack
import capcut_writer as cw

US = cw.US
TRANSITIONS = ("Pull in", "Swoosh Left", "Left", "Pull the screen left")
WOOSH_BEFORE_S = 0.24  # puts the loudest point of CapCut's "Woosh" on the cut


class BrollError(cw.WriteError):
    pass


def _snap(d: cw.Draft, t_us: float) -> int:
    f = d._frame()
    return int(round(round(t_us / f) * f))


def _fill_scale(d: cw.Draft, path: str, w: int, h: int) -> float:
    """Scale that makes the clip cover the whole canvas (CapCut fits it inside at scale 1)."""
    cv = d.data.get("canvas_config") or {}
    W, H = float(cv.get("width") or 1080), float(cv.get("height") or 1920)
    w, h = ctrack._dims({"path": path, "width": w, "height": h, "type": "video"})
    if not w or not h:
        return 1.0
    fit = min(W / w, H / h)
    cover = max(W / w, H / h)
    return round(cover / fit, 4)


def _sounds(woosh: str | list[str | dict[str, Any]] | None) -> list[tuple[str, float]]:
    """(library sound, how long before the cut it starts), taken in turn."""
    out = []
    for w in [woosh] if isinstance(woosh, (str, dict)) else woosh or []:
        w = w if isinstance(w, dict) else {"name": w}
        if not w.get("name"):
            raise BrollError('woosh is a sound name, or a list of names / {"name": "...", "before_s": 0.24}.')
        out.append((str(w["name"]), float(w.get("before_s", WOOSH_BEFORE_S))))
    return out


def plan(d: cw.Draft, items: list[dict[str, Any]], hits: dict[int, dict[str, Any]], default_lead: float,
         default_tail: float) -> list[dict[str, Any]]:
    """Work out each insert's span (µs) from at_s / the phrase's timing."""
    out = []
    for i, it in enumerate(items):
        if not it.get("path"):
            raise BrollError(f"item {i}: path (the B-roll file) is missing.")
        info = cw.probe(it["path"])
        if info["kind"] == "audio":
            raise BrollError(f"item {i}: {it['path']} has no picture.")
        lead = float(it.get("lead_s", default_lead))
        if it.get("at_s") is not None:
            t0 = float(it["at_s"])
            t1 = t0 + float(it.get("duration_s") or 2.0)
        elif i in hits:
            h = hits[i]
            t0 = float(h["start_s"]) - lead
            span = float(h["end_s"]) - float(h["start_s"])
            t1 = t0 + float(it["duration_s"]) if it.get("duration_s") else \
                float(h["end_s"]) + float(it.get("tail_s", default_tail))
            if not it.get("duration_s") and t1 - t0 < 1.2:
                t1 = t0 + 1.2
            it = {**it, "_said": h.get("said"), "_match": h.get("match"), "_span": round(span, 3)}
        else:
            raise BrollError(f"item {i}: give at_s or a phrase that was found.")
        src = float(it.get("source_start_s") or 0.0)
        if info["kind"] == "video":
            avail = info["duration_us"] / US - src
            if avail <= 0.2:
                raise BrollError(f"item {i}: source_start_s is past the end of {it['path']}.")
            t1 = min(t1, t0 + avail)
        out.append({**it, "i": i, "t0": _snap(d, max(0.0, t0) * US), "t1": _snap(d, t1 * US), "info": info,
                    "src": src})
    out.sort(key=lambda x: x["t0"])
    for a, b in zip(out, out[1:]):
        if b["t0"] < a["t1"]:
            if b["t0"] - a["t0"] < 0.6 * US:
                raise BrollError(f"items {a['i']} and {b['i']} overlap; move one with at_s / duration_s.")
            a["t1"] = b["t0"]  # back to back: shorten the earlier one
    return out


def insert(d: cw.Draft, items: list[dict[str, Any]], hits: dict[int, dict[str, Any]], *, mode: str = "main",
           transition: str | None = "auto", transition_s: float = 0.4,
           woosh: str | list[str | dict[str, Any]] | None = "Woosh",
           fill: bool = True, lead_s: float = 0.1, tail_s: float = 0.3) -> dict[str, Any]:
    if mode not in ("main", "overlay"):
        raise BrollError('mode is "main" or "overlay".')
    sounds = _sounds(woosh)
    spans = plan(d, items, hits, lead_s, tail_s)
    main = next((t for t in d.tracks if t["type"] == "video"), None)
    if main is None:
        raise BrollError("The draft has no video track.")
    done, separated = [], []
    for k, sp in enumerate(spans):
        t0, t1 = sp["t0"], sp["t1"]
        info = sp["info"]
        scale = _fill_scale(d, info["path"], info.get("width") or 0, info.get("height") or 0) if fill else 1.0
        if mode == "overlay":
            r = d.add_media(info["path"], t0 / US, (t1 - t0) / US, sp["src"], None, 0.0, scale, 0.0, 0.0)
            seg_id = r["segment_id"]
            try:
                d.set_clip_animation(seg_id, {"in": ("Fade In", 0.2), "out": ("Fade Out", 0.2)}, False)
            except Exception:  # noqa: BLE001 - animation names differ between CapCut versions; the insert stays
                pass
            done.append({"segment_id": seg_id, "start_s": t0 / US, "end_s": t1 / US, "file": info["path"],
                         "said": sp.get("_said")})
            continue
        # ---- main track: find the MC clip, keep its voice, cut the span out, put the B-roll in the gap
        host = next((s for s in main["segments"] if s["target_timerange"]["start"] <= t0 <
                     s["target_timerange"]["start"] + s["target_timerange"]["duration"]), None)
        if host is None:
            raise BrollError(f"item {sp['i']}: nothing on the main track at {t0 / US:.2f}s.")
        hend = host["target_timerange"]["start"] + host["target_timerange"]["duration"]
        if hend - t0 < 0.4 * US:  # the phrase starts right at a cut: begin on the next clip, no sliver
            nxt = next((s for s in main["segments"] if s["target_timerange"]["start"] == hend), None)
            if nxt is not None:
                t0, host = hend, nxt
                hend = host["target_timerange"]["start"] + host["target_timerange"]["duration"]
        if t1 > hend:
            t1 = hend  # stop at the MC clip's own cut
        if t1 - t0 < 0.4 * US:
            done.append({"item": sp["i"], "skipped": f"only {(t1 - t0) / US:.2f}s fits before the next cut on the "
                                                     "main track; give at_s / duration_s", "said": sp.get("_said")})
            continue
        hm = d._material_of(host)
        replaced_broll = hm.get("type") != "video" or (float(host.get("volume", 1.0)) <= 0.01
                                                       and not hm.get("has_sound_separated"))
        if hm.get("type") == "video" and hm.get("has_audio", True) and not hm.get("has_sound_separated") \
                and float(host.get("volume", 1.0)) > 0:
            r = caud.separate_audio(d, host["id"], None)
            separated.append(r["audio_segment_id"])
            host = d.find_segment(host["id"])[1]
        pieces = host
        if t0 > host["target_timerange"]["start"] + d._frame() / 2:
            pieces = d.find_segment(d.split_segment(host["id"], t0 / US)["second"]["segment_id"])[1]
        mid = pieces
        mend = mid["target_timerange"]["start"] + mid["target_timerange"]["duration"]
        if t1 < mend - d._frame() / 2:
            d.split_segment(mid["id"], t1 / US)
            mid = d.find_segment(mid["id"])[1]
        g0 = mid["target_timerange"]["start"]
        glen = mid["target_timerange"]["duration"]
        d.delete_segment(mid["id"])
        r = d.add_media(info["path"], g0 / US, glen / US, sp["src"], d.tracks.index(main), 0.0, scale, 0.0, 0.0)
        row = {"segment_id": r["segment_id"], "start_s": round(g0 / US, 3), "end_s": round((g0 + glen) / US, 3),
               "file": info["path"], "said": sp.get("_said"), "match": sp.get("_match")}
        if replaced_broll:
            row["note"] = "This span was already B-roll on the main track; it was replaced."
        if (sp["t1"] - t0) > glen + d._frame():
            row["shortened"] = "Stopped at the next cut on the main track."
        done.append(row)
    # ---- transitions + whooshes on MC <-> B-roll cuts (main mode)
    cuts = []
    if mode == "main" and transition:
        main["segments"].sort(key=lambda s: s["target_timerange"]["start"])
        ids = {x["segment_id"] for x in done if "segment_id" in x}
        segs = main["segments"]

        def talking(sg: dict[str, Any]) -> bool:
            """MC shot = a video clip whose sound is heard (or was moved to an audio track); B-roll is muted."""
            if sg["id"] in ids:
                return False
            m = d._material_of(sg)
            return m.get("type") == "video" and (bool(m.get("has_sound_separated")) or float(sg.get("volume", 1)) > 0.01)

        n = 0
        for a, b in zip(segs, segs[1:]):
            ae = a["target_timerange"]["start"] + a["target_timerange"]["duration"]
            if b["target_timerange"]["start"] != ae:
                continue
            if talking(a) == talking(b):
                continue  # MC->MC or B-roll->B-roll: straight cut
            if a["id"] not in ids and b["id"] not in ids:
                continue  # a cut this call did not make: leave it as the editor left it
            name = TRANSITIONS[n % len(TRANSITIONS)] if transition == "auto" else transition
            try:
                d.add_transition(a["id"], name, transition_s)
            except cw.WriteError as e:
                cuts.append({"at_s": round(ae / US, 3), "error": str(e)})
                continue
            n += 1
            cut = {"at_s": round(ae / US, 3), "transition": name}
            if sounds:
                sound, before = sounds[(n - 1) % len(sounds)]
                try:
                    caud.add_library_audio(d, sound, "sound", max(0.0, ae / US - before), None, None, 1.0)
                    cut["woosh_s"] = round(max(0.0, ae / US - before), 3)
                    cut["woosh"] = sound
                except Exception as e:  # noqa: BLE001
                    cut["woosh_error"] = str(e)[:120]
            cuts.append(cut)
    return {"inserted": done, "voice_separated": separated, "cuts": cuts, "mode": mode}
