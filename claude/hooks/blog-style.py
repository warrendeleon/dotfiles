"""Read-only local comparisons for one blog post or a planned series entry."""
import argparse
from collections import Counter, defaultdict
from datetime import datetime
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from zoneinfo import ZoneInfo

import prose_style

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
BLOG = Path.home() / "Developer/warrendeleon/warrendeleon.com/src/content/blog"
LIMIT = 1500  # Serialized brief in characters. Keep the evidence in the local details file.
CACHE_VERSION = 4
LOCALES = ("en", "es", "ca", "tl")


def lint_module():
    if "writing-lint" in sys.modules:
        return sys.modules["writing-lint"]
    spec = importlib.util.spec_from_file_location("writing-lint", HERE / "writing-lint.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


writing = lint_module()


def metadata(text):
    header = re.match(r"\ufeff?---[ \t]*\r?\n(.*?)^(?:---|\.\.\.)[ \t]*\r?$", text, re.S | re.M)
    return dict((key, value.strip().strip("\"'")) for key, value in re.findall(
        r"^(locale|series|publishDate|draft):[ \t]*([^\r\n]*)", header[1] if header else "", re.M))


def clean(line):
    return " ".join(re.sub(r"[\x00-\x1f*_\[\]~]", " ", line).split()).replace("’", "'")


def tokens(text):
    return [re.sub(r"^\d+$", "#", w) for w in prose_style.extract_words(text)]


def blocks(text):
    """Preserve line numbers. Exclude source material, quoted examples and visual components."""
    source = writing.Doc(text).masked
    source = re.sub(r"<(pre|code|script|style|svg|table|blockquote|q|figure)\b[^>]*>.*?</\1\s*>",
                    lambda m: "\n" * m[0].count("\n"), source, flags=re.I | re.S)
    paragraph = []
    start = 0
    for n, line in enumerate(source.split("\n") + [""], 1):
        stripped = line.strip()
        heading = re.match(r"^(#{1,6})\s+(.+)", stripped)
        bullet = re.match(r"^(?:[-*+]|\d+[.)])\s+(.+)", stripped)
        callout = re.match(r"^(?:>\s*(?:⚠|🚩|‼|\[!|🛑)|<\w+[^>]*class=['\"][^'\"]*\b(?:callout|warning)\b)", stripped, re.I)
        skip = (not stripped.strip("\x00 ") or line.startswith(("    ", "\t"))
                or stripped.startswith((">", "|", "<", "![", ":::")) or "|" in line
                or re.fullmatch(r"[-=*_ ]{3,}", stripped))
        if heading or bullet or callout or skip:
            if paragraph:
                yield "paragraph", start, " ".join(paragraph)
                paragraph.clear()
            if callout:
                yield "callout", n, ""
            elif heading:
                yield "heading", n, clean(heading[2])
            elif bullet and not skip:
                yield "item", n, bullet[1]
            elif stripped:
                yield "break", n, ""
        else:
            if not paragraph:
                start = n
            paragraph.append(stripped)


def digest(phrase):
    return hashlib.blake2b(phrase.encode(), digest_size=10).hexdigest()


def profile(text, locale, phrases=None):
    """Store hashes of phrases, never a copy of the article in the cache."""
    signals, headings, paragraphs, habits = {}, [], [], defaultdict(list)
    grams = []
    lists, bold, warnings = [], [], []
    starts = defaultdict(list)

    def signal(kind, value, line):
        if value:
            signals.setdefault(kind + "|" + value[:95], line)

    def finish_list():
        if len(lists) == 3:
            habits["three-item lists"].append(lists[0])
        lists.clear()

    short_run, lead_run = [], []
    for kind, n, raw in blocks(text):
        if kind != "paragraph":
            short_run.clear()
            lead_run.clear()
        if kind != "item":
            finish_list()
        if kind == "heading":
            if "?" in raw:
                habits["check rhetorical questions"].append(n)
            title = " ".join(tokens(raw))
            if title:
                headings.append((n, title))
                signal("heading", title, n)
            if locale == "en" and re.match(r"^(?:in conclusion|conclusion|summary|recap|key takeaways|series wrap-up|what you built|what's next)\b", title):
                habits["check whether the ending adds a decision"].append(n)
            continue
        if kind == "callout":
            warnings.append(n)
        if kind not in ("item", "paragraph"):
            continue
        if kind == "item":
            lists.append(n)
        raw = re.sub(r'“[^”\n]+”|"[^"\n]+"', lambda m: "\x00" * len(m[0]), raw)
        if re.search(r"\*\*.+?\*\*|__.+?__|<strong\b", raw):
            bold.append(n)
        line = clean(re.sub(r'<[^>]+>', ' ', raw))
        words = tokens(line)
        if not words:
            continue
        if locale == "en":
            if re.search(r"\b(?:most|all|nearly every|almost every) (?:\w+ ){0,3}(?:developers?|engineers?|teams?|people|projects?|apps?)\b", line, re.I):
                habits["check evidence for generalisation"].append(n)
            if re.search(r"\b(?:here's (?:the (?:catch|twist|kicker)|where it gets)|but wait|little did I know|what happened next|everything changed|the plot thickens|spoiler alert)\b", line, re.I):
                habits["staged suspense"].append(n)
            if re.search(r"\b(?:why (?:this|it|that) matters|this (?:is|matters) because|the reason this matters|this is (?:important|crucial) because)\b", line, re.I):
                habits["repeated explanation of stakes"].append(n)
            if re.search(r"\b\w+(?: \w+){0,2}, \w+(?: \w+){0,2},? (?:and|or) \w+[\w -]{0,22}[.!?]", line, re.I):
                habits["repeated prose triples"].append(n)
        for fragment in re.split(r'\x00+|[.!?;:]|<[^>]+>', raw):
            parts = tokens(clean(fragment))
            for i in range(len(parts) - 5):
                phrase = " ".join(parts[i:i+6])
                key = digest(phrase)
                grams.append(key)
                if phrases is not None:
                    phrases.setdefault(key, (n, phrase))
        if kind == "item":
            continue
        paragraphs.append((n, words))
        if len(words) >= 4:
            prefix = " ".join(words[:3])
            starts[prefix].append(n)
            signal("transition", prefix, n)
        sentences = prose_style.extract_sentences(line)
        sizes = [len(tokens(s)) for s in sentences]
        shape = "".join("S" if size <= 5 else "M" if size <= 16 else "L" for size in sizes)
        if len(shape) >= 5 or "SSS" in shape:
            signal("sentence lengths", shape[:6], n)
        for size in sizes:
            if size > 5:
                short_run.clear()
                continue
            short_run.append(n)
            if len(short_run) == 3:
                habits["three consecutive short sentences"].append(short_run[0])
        bold_lead = raw.startswith(("**", "__", "<strong"))
        if not bold_lead or (lead_run and lead_run[-1][1] != words[0]):
            lead_run.clear()
        if bold_lead:
            lead_run.append((n, words[0]))
            if len(lead_run) == 3:
                habits["consecutive bold leads with the same opening"].append(lead_run[0][0])
                signal("bold sequence", words[0], lead_run[0][0])
        if "?" in line:
            habits["check rhetorical questions"].append(n)
        if locale == "en" and len(paragraphs) <= 2 and re.search(
                r"\b(?:this (?:post|article|tutorial|guide) (?:will|covers|explains|builds|shows|walks|is about)|in this (?:post|article|guide|tutorial)|by the end of this (?:post|article|guide|tutorial))\b", line, re.I):
            habits["opening announces the article"].append(n)
    finish_list()
    for prefix, lines in starts.items():
        if len(lines) >= 3:
            habits["paragraphs starting with " + prefix] = lines
    for (n, a), (_, b) in zip(headings, headings[1:]):
        signal("section order", a + " → " + b, n)
    if paragraphs:
        # A heading sequence misses a recurring rhythm across different subjects.
        for side, sample in (("opening rhythm", paragraphs[:3]), ("closing rhythm", paragraphs[-3:])):
            if len(sample) == 3:
                shape = " ".join("short" if len(w) <= 10 else "medium" if len(w) <= 36 else "long" for _, w in sample)
                if len(set(shape.split())) > 1:
                    signal(side, shape, sample[0][0])
        for kind, (n, words) in (("opening", paragraphs[0]), ("ending", paragraphs[-1])):
            signal(kind, " ".join(words[:3]), n)
        for n, words in paragraphs[-3:]:
            if locale == "en" and re.search(r"\b(?:the next post|next in the series|in the next|to sum up|in summary|we've (?:seen|covered|built))\b", " ".join(words)):
                habits["recap or next-post preview"].append(n)
    if len(bold) >= 4 and len(bold) * 3 >= len(paragraphs):
        habits["frequent bold leads or emphasis"] = bold
    if len(warnings) >= 3:
        habits["repeated warning callouts"] = warnings
    repeated = {"three-item lists", "repeated prose triples", "repeated explanation of stakes"}
    return dict(signals=signals, grams=sorted(set(grams)),
                habits={k: v for k, v in habits.items() if k not in repeated or len(v) > 1})


def cached_profile(folder, data, locale):
    key = hashlib.sha256(f"{CACHE_VERSION}:{locale}:".encode() + data).hexdigest()
    path = folder / (key + ".json")
    try:
        record = json.loads(path.read_bytes())
        if (isinstance(record, dict) and isinstance(record.get("signals"), dict)
                and isinstance(record.get("grams"), list) and isinstance(record.get("habits"), dict)):
            return record
    except (OSError, ValueError):
        pass
    record = profile(data.decode("utf-8-sig"), locale)
    try:
        folder.mkdir(parents=True, mode=0o700, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=folder, mode="w", delete=False) as tmp:
            json.dump(record, tmp, separators=(",", ":"))
        os.replace(tmp.name, path)
    except OSError:
        pass  # A read-only cache must not prevent a comparison.
    return record


def compact(report):
    """Bound the prompt even when a whole series shares a long closing section."""
    brief = {key: report[key] for key in ("locale", "peers", "seriesPeers")}
    brief["habits"] = []
    brief["matches"] = []
    seen = Counter()
    for label, lines in report["habits"].items():
        brief["habits"].append([label, len(lines), lines[:3]])
    for m in report["matches"]:
        if seen[m["kind"]] >= 2:
            continue
        seen[m["kind"]] += 1
        brief["matches"].append([m["kind"], m["pattern"], m["line"], m["posts"], m["seriesPosts"]])
    while len(json.dumps(brief)) > LIMIT:
        field = max(("habits", "matches"), key=lambda name: len(json.dumps(brief[name])))
        brief[field].pop()
    return brief


def compare(target=None, text=None, *, root=None, series="", locale="en", cache=None):
    """English owns series membership and dates. Never compare across languages."""
    detached = False
    if target:
        target = Path(target).resolve()
        text = target.read_text() if text is None else text
        meta = metadata(text)
        locale = meta.get("locale") or locale
        if locale not in LOCALES:
            raise ValueError("unsupported blog locale")
        if root is None:
            detached = locale != "en" and target.parent.name != locale
            root = target.parent.parent if locale != "en" and not detached else target.parent
    root = Path(root or BLOG).resolve()
    directory = root if locale == "en" or detached else root / locale
    if not directory.is_dir() or directory.is_symlink():
        raise ValueError("missing blog directory for " + locale)
    cache = cache or Path.home() / ".claude/cache/blog-style"
    if target:
        source = root / target.name
        if locale != "en" and not detached and source.is_file() and not source.is_symlink():
            meta.update(metadata(source.read_text()))
        series = meta.get("series", series)
    now = datetime.now(ZoneInfo("Europe/London"))
    # Published articles only see published peers. A future draft can see earlier instalments.
    cutoff = now.strftime("%Y-%m-%dT%H:%M")
    if target and meta.get("publishDate"):
        cutoff = max(cutoff, meta["publishDate"] + "T08:30")
    phrases = {}
    current = profile(text, locale, phrases) if target else None
    signals = defaultdict(list)
    same = set()
    peers = 0
    for path in sorted(directory.glob("*.md")):
        if path.is_symlink() or not path.is_file() or target and path.name == target.name:
            continue
        data = path.read_bytes()
        info = metadata(data.decode("utf-8-sig"))
        if info.get("locale") != locale:
            continue
        if locale != "en" and not detached:
            original = root / path.name
            if original.is_symlink() or not original.is_file():
                continue
            info = metadata(original.read_text())
        date = info.get("publishDate", "")
        if info.get("draft", "").casefold() == "true" or (date and date + "T08:30" > cutoff):
            continue
        if series and series == info.get("series"):
            same.add(path.name)
        if not target and series and path.name not in same:
            continue
        peers += 1
        peer = cached_profile(cache, data, locale)
        for key, line in peer["signals"].items():
            if not current or key in current["signals"]:
                signals[key].append((path.name, line))
        if phrases:
            for key in phrases.keys() & peer["grams"]:
                signals["phrase|" + phrases[key][1]].append((path.name, None))

    matches = []
    order = ["opening", "ending", "section order", "heading", "bold sequence", "phrase", "transition", "opening rhythm", "closing rhythm", "sentence lengths"]
    for key, references in signals.items():
        kind, pattern = key.split("|", 1)
        n = len(references)
        series_posts = sum(name in same for name, _ in references)
        if n < 2 and (not target or not series_posts) and kind != "phrase":
            continue
        if kind == "sentence lengths" and (n < 2 or (len(set(pattern)) == 1 and pattern != "SSS")):
            continue
        if kind.endswith("rhythm") and series_posts < 2:
            continue
        if kind == "heading" and pattern in ("sources", "references"):
            continue
        if kind == "transition" and n < 2:
            continue
        line = current["signals"].get(key) if current else None
        if kind == "phrase":
            line = phrases[digest(pattern)][0]
        references.sort(key=lambda pair: pair[0] not in same)
        matches.append(dict(kind=kind, pattern=pattern, line=line, posts=n, seriesPosts=series_posts,
                            examples=references[:2]))
    matches.sort(key=lambda m: (order.index(m["kind"]), -m["seriesPosts"], -m["posts"], m["line"] or 0, m["pattern"]))
    # Suppress overlapping six-word windows and transitions that simply repeat the opening.
    selected, covered = [], set()
    edges = {m["pattern"] for m in matches if m["kind"] in ("opening", "ending")}
    for item in matches:
        kind, line = item["kind"], item["line"]
        if kind == "phrase" and (line in covered or len(covered) >= 12):
            continue
        if kind == "phrase":
            covered.add(line)
        if kind == "transition" and item["pattern"] in edges:
            continue
        selected.append(item)
    return dict(locale=locale, peers=peers, seriesPeers=len(same),
                habits=current["habits"] if current else {}, matches=selected)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("target", nargs="?", type=Path, help="existing Markdown article")
    source.add_argument("--series", help="compare published examples before starting a new article")
    parser.add_argument("--locale", choices=LOCALES, default="en")
    parser.add_argument("--root", type=Path, help="blog folder containing the English posts")
    parser.add_argument("--details", action="store_true", help="include local evidence and source filenames")
    args = parser.parse_args()
    try:
        report = compare(args.target, root=args.root, locale=args.locale, series=args.series or "")
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(report if args.details else compact(report), ensure_ascii=False))


if __name__ == "__main__":
    main()
