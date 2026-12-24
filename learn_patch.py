# RXH@2026 v34b: section-aware study-note budget. Imported at the tail of learn.py,
# which rebinds append_note_points / note_block to these versions. ASCII source only.
import re


def _L():
    import learn
    return learn


def append_note_points(app_dir, doc_name, points, cfg=None):
    """Merge points into the note; compression is per-section so one book
    can never squeeze another book out of the notebook."""
    L = _L()
    pts = ["- " + p for p in L._clean_points(points)]
    if not pts:
        return True
    head = "## %s" % str(doc_name or "").strip()
    if head.strip() == "##":
        return False
    user_extra = L.user_zone_of_note(app_dir, cfg)
    secs = L._split_sections(L.read_note(app_dir, cfg))
    got = -1
    for k, (h, _ls) in enumerate(secs):
        if h == head:
            got = k
            break
    if got < 0:
        secs.append((head, []))
        got = len(secs) - 1
    old = [x.strip() for x in secs[got][1] if x.strip()]
    keep = [x for x in old if (not x.startswith("- ")) or x not in pts]
    merged = []
    for x in keep + pts:
        if x not in merged:
            merged.append(x)
    secs[got] = (head, merged)
    body = L._join_sections(secs)
    lim = int(L.study_cfg(cfg)["study_note_chars"])
    guard = 0
    while len(body) > lim and guard < 5000:
        guard += 1
        secs = L._split_sections(body)
        cand, best = -1, -1
        for k, (h, ls) in enumerate(secs):
            if not h.startswith("## "):
                continue
            n = sum(len(x) + 1 for x in ls if x.strip().startswith("- "))
            if n > best:
                cand, best = k, n
        if cand < 0:
            break
        h, ls = secs[cand]
        cut = False
        for m, x in enumerate(ls):
            if x.strip().startswith("- "):
                del ls[m]
                cut = True
                break
        if cut:
            secs[cand] = (h, [x for x in ls if x.strip()])
        else:
            del secs[cand]
        body = L._join_sections(secs)
    return L.write_note(app_dir, body, user_extra, cfg)


def note_block(app_dir, cfg=None, budget=0, name=""):
    """Inject the whole note but split the budget per book (tail kept)."""
    L = _L()
    orig = getattr(L, "_note_block_orig", None)
    if orig is None:
        return ""
    try:
        b = int(budget if budget else L.study_cfg(cfg)["study_inject_chars"])
    except (TypeError, ValueError):
        return ""
    if b <= 0:
        return ""
    body = L.read_note(app_dir, cfg)
    if not body.strip():
        return ""
    full = orig(app_dir, cfg, b, name)
    if not full:
        return ""
    nl = full.find(chr(10))
    if nl < 0:
        return ""
    head = full[:nl + 1]
    left = max(0, b - len(head))
    if len(body.strip()) <= left:
        return full
    text = re.sub(r"\n{2,}", "\n", body).strip()
    mark = getattr(L, "USER_MARK", "@@")
    i = text.find(mark)
    extra = ""
    if i >= 0:
        extra = text[i:].strip()
        if len(extra) > 160:
            extra = extra[-160:]
        left = max(0, left - len(extra) - 1)
        text = text[:i]
    secs = [x for x in L._split_sections(text) if x[0].startswith("## ")]
    parts = []
    if secs:
        per = max(80, left // len(secs))
        for h, ls in secs:
            s = L._join_sections([(h, [x for x in ls if x.strip()])])
            if len(s) > per:
                s = s[-per:]
            parts.append(s)
        blk = chr(10).join(parts)
    else:
        blk = text.strip()
        if len(blk) > left:
            blk = blk[-left:]
    if extra:
        blk = blk + chr(10) + extra
    if left > 0 and len(blk) > left:
        blk = blk[len(blk) - left:]
    elif left == 0:
        blk = ""
    return head + blk
