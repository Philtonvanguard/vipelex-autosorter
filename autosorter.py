"""AutoSorter: a private, local file organizer.

Nothing leaves the computer unless you point it at an AI model yourself.
    python autosorter.py             open the app
    python autosorter.py --selftest  run the safety check
"""
import hashlib, html, json, os, queue, re, stat, string, subprocess, sys, tempfile, threading
import urllib.request, webbrowser, zipfile
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

STATE_DIR = ".autosorter"  # undo logs and reports live here, inside the sorted folder

CATEGORIES = {
    "Images": "jpg jpeg png gif bmp webp heic heif tif tiff svg ico raw cr2 nef arw dng",
    "Videos": "mp4 mov avi mkv wmv flv webm m4v 3gp mts",
    "Audio": "mp3 wav flac aac ogg m4a wma aiff opus mid midi",
    "Documents": "doc docx odt rtf txt md pages tex",
    "PDFs": "pdf",
    "Spreadsheets": "xls xlsx xlsm ods csv tsv numbers",
    "Presentations": "ppt pptx odp key",
    "Ebooks": "epub mobi azw azw3 djvu",
    "Archives": "zip rar 7z tar gz bz2 xz tgz iso dmg",
    "Installers": "exe msi msix appx apk",
    "Code": "py js ts jsx tsx html htm css json xml yml yaml sh bat ps1 java c cpp h cs go rs php rb sql ipynb",
    "Design": "psd ai xd fig sketch indd blend obj fbx stl",
    "Fonts": "ttf otf woff woff2",
}
EXT_CAT = {e: c for c, exts in CATEGORIES.items() for e in exts.split()}
OUR_DIRS = set(CATEGORIES) | {"Screenshots", "Finance", "Duplicates", "Other", STATE_DIR}
LABEL = {"Images": "Photo", "Screenshots": "Screenshot", "Videos": "Video", "Audio": "Recording",
         "Documents": "Document", "PDFs": "Document", "Spreadsheets": "Spreadsheet",
         "Presentations": "Presentation", "Finance": "Financial Record"}
FINANCE = r"\b(invoice|receipt|bank statement|tax|taxes|w ?2|w ?9|1099|pay ?slip|pay ?stub|paycheck)\b"
SKIP_NAMES = {"desktop.ini", "thumbs.db", ".ds_store"}
SKIP_EXT = {"ini", "dll", "sys", "lnk", "url", "tmp", "crdownload", "part", "partial", "opdownload", "lock"}
PROJECT_MARKERS = (".git", ".hg", ".svn", "package.json", "pyproject.toml", "requirements.txt",
                   "Cargo.toml", "go.mod", "pom.xml", "node_modules", ".venv", "venv")
GENERIC = set("img image images dsc dscn dcim pxl mvimg pano burst photo pic picture vid video mov scan scanned "
              "screenshot screen shot capture snip document doc untitled new file download whatsapp signal "
              "snapchat received copy at from of on am pm recording audio voice memo export output edited edit rec".split())
TEXT_EXT = {"txt", "md", "csv", "tsv", "json", "log", "py", "js", "ts", "html", "htm", "xml", "yml", "yaml", "rtf", "tex", "sql"}
DATE_RE = re.compile(r"(?<!\d)(19\d{2}|20\d{2})[-_. ]?(0[1-9]|1[0-2])[-_. ]?(0[1-9]|[12]\d|3[01])")


# ---------- naming ----------

def clean_words(text):
    slug = " " not in text  # my-trip-notes style: dashes are separators
    text = re.sub(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}"            # uuids
                  r"|(?<!\d)\d{1,2}[.:]\d{2}[.:]\d{2}(?!\d)\s*(am|pm)?"     # 10.11.12 times
                  r"|\(\d+\)|\[\d+\]|-\s*copy\b|\bcopy of\b", " ", text, flags=re.I)
    text = re.sub(r"[_.-]+" if slug else r"[_.]+", " ", text)
    text = re.sub(r"\b[0-9a-f]{12,}\b|\b\d{9,}\b", " ", text, flags=re.I)  # hashes, timestamps
    text = re.sub(r"[^\w\s&'()-]", " ", text)
    return re.sub(r"\s+", " ", text).strip(" -'")


def name_date(stem):
    for m in DATE_RE.finditer(stem):
        try:
            return datetime(*map(int, m.groups()))
        except ValueError:
            pass
    return None


def smart_name(p, cat, date, date_prefix, ai_text=None):
    text = clean_words(DATE_RE.sub("_", ai_text or p.stem))
    if not text or all(w.isdigit() or w.lower() in GENERIC for w in text.split()):
        text = LABEL.get(cat, "File")
    if text.islower() or text.isupper():
        text = string.capwords(text)
    text = text[:60].strip()
    return (f"{date:%Y-%m-%d} {text}" if date_prefix else text) + p.suffix.lower()


def categorize(p):
    cat = EXT_CAT.get(p.suffix.lower().lstrip("."), "Other")
    words = clean_words(p.stem).lower()
    if cat == "Images" and re.search(r"\b(screen ?shot|screen ?capture|snip)", words):
        return "Screenshots"
    if cat in ("Documents", "PDFs", "Spreadsheets", "Images", "Other") and re.search(FINANCE, words):
        return "Finance"
    return cat


# ---------- safety ----------

def unsafe_root(r):
    r = Path(r).resolve()
    if r.parent == r:
        return "a whole drive"
    if r == Path.home().resolve():
        return "your whole user folder"
    for var in ("SystemRoot", "WINDIR", "ProgramFiles", "ProgramFiles(x86)", "ProgramData", "APPDATA", "LOCALAPPDATA"):
        v = os.environ.get(var)
        if v and (r == Path(v).resolve() or Path(v).resolve() in r.parents):
            return f"system folders ({v})"
    for m in PROJECT_MARKERS:
        if (r / m).exists():
            return f"a code project folder (it contains {m})"
    return None


def is_hidden(p, st=None):
    try:
        st = st or p.stat()
    except OSError:
        return True
    attrs = getattr(st, "st_file_attributes", 0)
    return p.name.startswith((".", "$", "~$")) or bool(attrs & (stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM))


def skip_reason(p, st):
    if p.name.lower() in SKIP_NAMES or is_hidden(p, st):
        return "protected: hidden or system file"
    if p.suffix.lower().lstrip(".") in SKIP_EXT:
        return "protected: shortcut, setting, or unfinished download"
    return None


def hide(path):
    if os.name == "nt":
        import ctypes
        ctypes.windll.kernel32.SetFileAttributesW(str(path), 2)


def free_path(dest, taken=()):
    cand, n = dest, 2
    while cand.exists() or str(cand).lower() in taken:
        cand = dest.with_name(f"{dest.stem} ({n}){dest.suffix}")
        n += 1
    return cand


def prune(d, root):
    """Remove folders this run emptied. rmdir refuses non-empty folders, so nothing else is touched."""
    while d != root and root in d.parents:
        try:
            d.rmdir()
        except OSError:
            return
        d = d.parent


# ---------- reading files ----------

def read_text(p, limit=3000):
    ext = p.suffix.lower().lstrip(".")
    try:
        if ext in ("docx", "pptx", "xlsx"):  # Office files are zips of XML
            with zipfile.ZipFile(p) as z:
                parts = [n for n in z.namelist() if re.match(r"(word/document|ppt/slides/slide\d+|xl/sharedStrings)\.xml$", n)]
                raw = " ".join(z.open(n).read(200_000).decode("utf-8", "ignore") for n in parts[:20])
            return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", raw))[:limit].strip()
        if ext in TEXT_EXT:
            with open(p, encoding="utf-8", errors="ignore") as f:
                return f.read(limit).strip()
    except (OSError, zipfile.BadZipFile):
        pass
    return ""


def file_hash(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def find_dupes(files):
    """Same size, then same hash. The oldest copy stays; the rest are moved aside, never deleted."""
    by_size = {}
    for p, st in files:
        if st.st_size:
            by_size.setdefault(st.st_size, []).append((st.st_mtime, p))
    dupes = {}
    for group in by_size.values():
        if len(group) < 2:
            continue
        by_hash = {}
        for _, p in sorted(group):
            try:
                by_hash.setdefault(file_hash(p), []).append(p)
            except OSError:
                pass
        for same in by_hash.values():
            for p in same[1:]:
                dupes[p] = same[0]
    return dupes


def ask_ai(cfg, name, text):
    """Any OpenAI-compatible endpoint: Ollama, LM Studio, llama.cpp, Jan, or a hosted API."""
    prompt = ("Suggest a short, descriptive file name (2 to 6 words) for this file based on its content. "
              "Reply with only the name: no extension, no date, no quotes.\n\n"
              f"Current name: {name}\n\nContent:\n{text}")
    body = json.dumps({"model": cfg["model"], "temperature": 0.2,
                       "messages": [{"role": "user", "content": prompt}]}).encode()
    headers = {"Content-Type": "application/json"}
    if cfg.get("key"):
        headers["Authorization"] = "Bearer " + cfg["key"]
    req = urllib.request.Request(cfg["url"].rstrip("/") + "/chat/completions", body, headers)
    with urllib.request.urlopen(req, timeout=90) as r:
        reply = json.load(r)["choices"][0]["message"]["content"]
    reply = re.sub(r"<think>.*?</think>", "", reply, flags=re.S).strip()  # reasoning models
    return reply.splitlines()[0][:80] if reply else None


# ---------- plan, apply, undo ----------

def iter_files(root, recurse):
    for dirpath, dirnames, filenames in os.walk(root):
        d = Path(dirpath)
        if d == root:
            dirnames[:] = [n for n in dirnames if n not in OUR_DIRS and not is_hidden(d / n)] if recurse else []
        elif any((d / m).exists() for m in PROJECT_MARKERS):
            dirnames[:] = []  # never pull files out of a code project
            continue
        else:
            dirnames[:] = [n for n in dirnames if not is_hidden(d / n)]
        for f in filenames:
            yield d / f


def build_plan(root, opts, post=lambda it: None, say=lambda s: None):
    root = Path(root).resolve()
    found = []
    for p in iter_files(root, opts["recurse"]):
        try:
            st = p.stat()
        except OSError:
            continue
        found.append((p, st, skip_reason(p, st)))
    say(f"Found {len(found)} files. Checking for duplicates...")
    dupes = find_dupes([(p, st) for p, st, why in found if not why]) if opts["dupes"] else {}
    ai, items, taken = opts.get("ai"), [], set()
    for i, (p, st, why) in enumerate(found):
        it = {"src": p, "size": st.st_size, "cat": "", "dest": None, "status": "ready", "note": ""}
        if why:
            it.update(status="skipped", note=why)
        else:
            cat = categorize(p)
            date = name_date(p.stem) or datetime.fromtimestamp(min(st.st_mtime, st.st_ctime))
            ai_text = None
            if ai and opts["rename"]:
                text = read_text(p)
                if text:
                    say(f"Asking your AI model about {p.name} ({i + 1} of {len(found)})")
                    try:
                        ai_text = ask_ai(ai, p.name, text)
                    except Exception as e:
                        ai = None  # stop asking; built-in rules take over
                        it["note"] = f"AI model unreachable, using built-in rules ({e})"
            name = smart_name(p, cat, date, opts["date"], ai_text) if opts["rename"] else p.name
            if p in dupes:
                cat, it["note"] = "Duplicates", f"same content as {dupes[p].name}"
            folder = root / cat / str(date.year) if opts["year"] else root / cat
            dest = free_path(folder / name, taken)
            taken.add(str(dest).lower())
            it.update(cat=cat, dest=dest)
        items.append(it)
        post(it)
    ready = sum(it["status"] == "ready" for it in items)
    say(f"{ready} files ready, {len(items) - ready} protected. Review the list, then press Apply.")
    return items


def apply_plan(root, items):
    root = Path(root).resolve()
    logdir = root / STATE_DIR
    logdir.mkdir(exist_ok=True)
    hide(logdir)
    log_path, moved = logdir / f"undo-{datetime.now():%Y%m%d-%H%M%S}.jsonl", 0
    with open(log_path, "a", encoding="utf-8") as log:  # one line per move, so a crash still leaves an undo trail
        for it in items:
            if it["status"] != "ready":
                continue
            src, dest = it["src"], it["dest"]
            try:
                if root not in dest.resolve().parents:
                    raise OSError("destination is outside the folder")
                dest.parent.mkdir(parents=True, exist_ok=True)
                if dest.exists():
                    dest = free_path(dest)  # something new appeared since Preview
                os.rename(src, dest)  # Windows refuses to overwrite, so no file is ever replaced
            except OSError as e:
                it["status"], it["note"] = "error", e.strerror or str(e)
                continue
            log.write(json.dumps({"from": str(src), "to": str(dest)}) + "\n")
            log.flush()
            it["status"], it["dest"] = "moved", dest
            moved += 1
            prune(src.parent, root)
    if not moved:
        log_path.unlink()
    return moved


def undo_last(root):
    root = Path(root).resolve()
    logs = sorted((root / STATE_DIR).glob("undo-*.jsonl"))
    if not logs:
        return "Nothing to undo."
    moves = [json.loads(line) for line in logs[-1].read_text(encoding="utf-8").splitlines() if line.strip()]
    failed = []
    for m in reversed(moves):
        now, back = Path(m["to"]), Path(m["from"])
        try:
            if back.exists():
                raise FileExistsError(back)
            back.parent.mkdir(parents=True, exist_ok=True)
            os.rename(now, back)
            prune(now.parent, root)
        except OSError:
            failed.append(m)
    if failed:
        logs[-1].write_text("".join(json.dumps(m) + "\n" for m in reversed(failed)), encoding="utf-8")
        return (f"Put back {len(moves) - len(failed)} files. {len(failed)} could not be put back "
                "(moved, renamed, or open). Press Undo last again to retry.")
    logs[-1].rename(logs[-1].with_suffix(".undone"))
    return f"Put back {len(moves)} files."


# ---------- report and search ----------

def human(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def write_report(root, items):
    root = Path(root).resolve()
    d = root / STATE_DIR
    d.mkdir(exist_ok=True)
    hide(d)
    cats, statuses = {}, {}
    for it in items:
        c = cats.setdefault(it["cat"] or "Protected", [0, 0])
        c[0] += 1
        c[1] += it["size"]
        statuses[it["status"]] = statuses.get(it["status"], 0) + 1
    dup = [it for it in items if it["cat"] == "Duplicates"]
    e = html.escape
    rel = lambda p: str(p.relative_to(root)) if p else ""
    cat_rows = "".join(f"<tr><td>{e(c)}</td><td>{n}</td><td>{human(s)}</td></tr>" for c, (n, s) in sorted(cats.items()))
    rows = "".join(f"<tr><td>{e(it['status'])}</td><td>{e(rel(it['src']))}</td><td>{e(it['cat'])}</td>"
                   f"<td>{e(rel(it['dest']))}</td><td>{human(it['size'])}</td><td>{e(it['note'])}</td></tr>" for it in items)
    page = f"""<!doctype html><meta charset="utf-8"><title>AutoSorter Report</title>
<style>body{{font:14px system-ui,sans-serif;margin:24px;color:#222}}table{{border-collapse:collapse;margin:10px 0 28px}}
td,th{{border:1px solid #ddd;padding:4px 10px;text-align:left}}th{{background:#f4f4f4}}</style>
<h1>AutoSorter Report</h1>
<p><b>Folder:</b> {e(str(root))}<br><b>Created:</b> {datetime.now():%Y-%m-%d %H:%M}<br>
<b>Files:</b> {len(items)} ({e(", ".join(f"{n} {s}" for s, n in statuses.items()))}), {human(sum(it['size'] for it in items))} total<br>
<b>Duplicates:</b> {len(dup)} files, {human(sum(it['size'] for it in dup))} you could free up after checking them</p>
<h2>By category</h2><table><tr><th>Category</th><th>Files</th><th>Size</th></tr>{cat_rows}</table>
<h2>Every file</h2><table><tr><th>Status</th><th>Original</th><th>Category</th><th>New location</th><th>Size</th><th>Note</th></tr>{rows}</table>"""
    out = d / f"report-{datetime.now():%Y%m%d-%H%M%S}.html"
    out.write_text(page, encoding="utf-8")
    return out


def search_files(root, query, deep, post, limit=2000):
    words, n = query.lower().split(), 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in ("node_modules", STATE_DIR) and not d.startswith(".")]
        for f in filenames:
            p = Path(dirpath, f)
            hay = f"{f} {categorize(p)}".lower()
            if deep and not all(w in hay for w in words):
                hay += " " + read_text(p, 1_000_000).lower()
            if all(w in hay for w in words):
                try:
                    post(p, p.stat())
                except OSError:
                    continue
                n += 1
                if n >= limit:
                    return n
    return n


# ---------- app ----------

def run_app():
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    APP = "AutoSorter"
    win = tk.Tk()
    win.title(APP)
    win.geometry("1180x700")
    win.minsize(820, 460)
    q, state, hits = queue.Queue(), {"items": [], "root": None, "busy": False}, []

    status = tk.StringVar(value="Pick a folder and press Preview. Nothing moves until you press Apply.")
    ttk.Label(win, textvariable=status, anchor="w", padding=(10, 4)).pack(side="bottom", fill="x")

    folder = tk.StringVar(value=str(Path.home() / "Downloads"))
    top = ttk.Frame(win, padding=(10, 10, 10, 4))
    top.pack(fill="x")
    ttk.Label(top, text="Folder").pack(side="left")
    ttk.Entry(top, textvariable=folder).pack(side="left", fill="x", expand=True, padx=6)
    ttk.Button(top, text="Browse...", command=lambda: folder.set(
        filedialog.askdirectory(initialdir=folder.get()) or folder.get())).pack(side="left")

    nb = ttk.Notebook(win)
    nb.pack(fill="both", expand=True, padx=10, pady=(4, 0))
    sort_tab, find_tab = ttk.Frame(nb, padding=8), ttk.Frame(nb, padding=8)
    nb.add(sort_tab, text="  Sort  ")
    nb.add(find_tab, text="  Search  ")

    def make_tree(parent, cols):
        fr = ttk.Frame(parent)
        fr.pack(fill="both", expand=True, pady=(8, 0))
        t = ttk.Treeview(fr, columns=[c[0] for c in cols], show="headings")
        for key, head, width in cols:
            t.heading(key, text=head)
            t.column(key, width=width, anchor="w")
        sb = ttk.Scrollbar(fr, orient="vertical", command=t.yview)
        t.configure(yscrollcommand=sb.set)
        t.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        return t

    def reveal(p):
        if os.name == "nt":
            subprocess.Popen(f'explorer /select,"{p}"')
        else:
            webbrowser.open(Path(p).parent.as_uri())

    def chosen_folder():
        r = Path(folder.get().strip()).expanduser()
        if not r.is_dir():
            messagebox.showerror(APP, "That folder does not exist.")
            return None
        return r.resolve()

    def busy():
        if state["busy"]:
            status.set("Still working, one moment.")
        return state["busy"]

    def run_bg(job):
        state["busy"] = True

        def work():
            try:
                job()
            except Exception as e:
                q.put(("status", f"Something went wrong: {e}"))
            finally:
                q.put(("done", None))
        threading.Thread(target=work, daemon=True).start()

    # --- Sort tab ---
    opts = {k: tk.BooleanVar(value=on) for k, on in
            [("rename", True), ("date", True), ("year", False), ("dupes", True), ("recurse", False), ("ai", False)]}
    row1 = ttk.Frame(sort_tab)
    row1.pack(fill="x")
    for k, text in [("rename", "Rename to clean names"), ("date", "Put the date in front"), ("year", "Group by year"),
                    ("dupes", "Move duplicates aside"), ("recurse", "Include subfolders")]:
        ttk.Checkbutton(row1, text=text, variable=opts[k]).pack(side="left", padx=(0, 14))
    row2 = ttk.Frame(sort_tab)
    row2.pack(fill="x", pady=6)
    ttk.Checkbutton(row2, text="Use my own AI model for names", variable=opts["ai"]).pack(side="left")
    ai_url, ai_model, ai_key = tk.StringVar(value="http://localhost:11434/v1"), tk.StringVar(value="llama3.2"), tk.StringVar()
    for text, var, width, show in [("Address", ai_url, 30, ""), ("Model", ai_model, 18, ""), ("Key (optional)", ai_key, 14, "*")]:
        ttk.Label(row2, text=text).pack(side="left", padx=(14, 4))
        ttk.Entry(row2, textvariable=var, width=width, show=show).pack(side="left")
    row3 = ttk.Frame(sort_tab)
    row3.pack(fill="x")
    filt = tk.StringVar()
    tree = make_tree(sort_tab, [("status", "Status", 80), ("file", "Original", 300), ("cat", "Category", 100),
                                ("new", "New location", 330), ("size", "Size", 70), ("note", "Note", 260)])

    def values(it):
        r = state["root"]
        return (it["status"], str(it["src"].relative_to(r)), it["cat"],
                str(it["dest"].relative_to(r)) if it["dest"] else "", human(it["size"]), it["note"])

    def show(i):
        vals = values(state["items"][i])
        if all(w in " ".join(vals).lower() for w in filt.get().lower().split()):
            tree.insert("", "end", iid=str(i), values=vals)

    def refresh(*_):
        tree.delete(*tree.get_children())
        for i in range(len(state["items"])):
            show(i)
    filt.trace_add("write", refresh)

    def preview():
        if busy():
            return
        r = chosen_folder()
        if not r:
            return
        problem = unsafe_root(r)
        if problem:
            return messagebox.showerror(APP, f"AutoSorter will not sort {problem}.\n"
                                             "Pick a normal folder such as Downloads, Desktop, or an old dump folder.")
        o = {k: var.get() for k, var in opts.items()}
        o["ai"] = None
        if opts["ai"].get():
            url = ai_url.get().strip()
            u = urlparse(url)
            if u.scheme not in ("http", "https") or not u.hostname:
                return messagebox.showerror(APP, "The AI address should look like http://localhost:11434/v1")
            if u.hostname not in ("localhost", "127.0.0.1", "::1") and not messagebox.askyesno(
                    APP, f"{u.hostname} is not on this computer.\n"
                         "The start of each text file will be sent there to get a name. Continue?"):
                return
            o["ai"] = {"url": url, "model": ai_model.get().strip(), "key": ai_key.get().strip()}
        state["items"], state["root"] = [], r
        refresh()
        status.set("Scanning...")
        run_bg(lambda: build_plan(r, o, lambda it: q.put(("item", it)), lambda s: q.put(("status", s))))

    def apply():
        if busy():
            return
        ready = sum(it["status"] == "ready" for it in state["items"])
        if not ready:
            return messagebox.showinfo(APP, "Nothing to move. Press Preview first.")
        if not messagebox.askyesno(APP, f"Move and rename {ready} files?\nYou can put them back with Undo last."):
            return
        moved = apply_plan(state["root"], state["items"])
        refresh()
        errors = sum(it["status"] == "error" for it in state["items"])
        status.set(f"Done. {moved} files organized."
                   + (f" {errors} could not be moved, see the Note column." if errors else "")
                   + " Press Report for a summary.")

    def undo():
        if busy():
            return
        r = chosen_folder()
        if r and messagebox.askyesno(APP, "Put the last batch of files back where they came from?"):
            status.set(undo_last(r))
            state["items"] = []
            refresh()

    def report():
        if not state["items"]:
            return messagebox.showinfo(APP, "Press Preview first. The report covers the current list.")
        out = write_report(state["root"], state["items"])
        webbrowser.open(out.as_uri())
        status.set(f"Report saved to {out}")

    def toggle(_e=None):
        for iid in tree.selection():
            it = state["items"][int(iid)]
            if it["status"] in ("ready", "excluded"):
                it["status"] = "excluded" if it["status"] == "ready" else "ready"
                tree.item(iid, values=values(it))

    def open_item(_e):
        if tree.focus():
            it = state["items"][int(tree.focus())]
            reveal(it["dest"] if it["status"] == "moved" else it["src"])

    for text, cmd in [("Preview", preview), ("Apply", apply), ("Undo last", undo), ("Report", report)]:
        ttk.Button(row3, text=text, command=cmd).pack(side="left", padx=(0, 6))
    ttk.Label(row3, text="Filter").pack(side="left", padx=(18, 4))
    ttk.Entry(row3, textvariable=filt, width=30).pack(side="left")
    ttk.Label(row3, text="Select rows and press Delete to leave those files alone. Double-click to open.",
              foreground="#666").pack(side="left", padx=12)
    tree.bind("<Delete>", toggle)
    tree.bind("<space>", toggle)
    tree.bind("<Double-1>", open_item)

    # --- Search tab ---
    sq, inside = tk.StringVar(), tk.BooleanVar()
    srow = ttk.Frame(find_tab)
    srow.pack(fill="x")
    entry = ttk.Entry(srow, textvariable=sq, width=50)
    entry.pack(side="left")
    ttk.Checkbutton(srow, text="Also look inside documents", variable=inside).pack(side="left", padx=12)
    ttk.Button(srow, text="Search", command=lambda: do_search()).pack(side="left")
    ttk.Label(srow, text="Type several words, such as invoice 2024. Category names work too.",
              foreground="#666").pack(side="left", padx=12)
    stree = make_tree(find_tab, [("name", "Name", 330), ("cat", "Category", 110), ("where", "Folder", 420),
                                 ("size", "Size", 80), ("mod", "Modified", 130)])

    def do_search():
        if busy():
            return
        r, text, deep = chosen_folder(), sq.get().strip(), inside.get()
        if not r or not text:
            return
        stree.delete(*stree.get_children())
        hits.clear()
        status.set("Searching...")

        def post(p, st):
            q.put(("hit", (p, (p.name, categorize(p), str(p.parent.relative_to(r)), human(st.st_size),
                               f"{datetime.fromtimestamp(st.st_mtime):%Y-%m-%d %H:%M}"))))
        run_bg(lambda: q.put(("status", f"{search_files(r, text, deep, post)} results. Double-click one to open its folder.")))

    entry.bind("<Return>", lambda _e: do_search())
    stree.bind("<Double-1>", lambda _e: stree.focus() and reveal(hits[int(stree.focus())]))

    def pump():
        try:
            for _ in range(500):  # cap per tick so the window stays responsive
                kind, val = q.get_nowait()
                if kind == "item":
                    state["items"].append(val)
                    show(len(state["items"]) - 1)
                elif kind == "hit":
                    hits.append(val[0])
                    stree.insert("", "end", iid=str(len(hits) - 1), values=val[1])
                elif kind == "status":
                    status.set(val)
                else:
                    state["busy"] = False
        except queue.Empty:
            pass
        win.after(50, pump)

    pump()
    win.mainloop()


def selftest():
    with tempfile.TemporaryDirectory() as d:
        r = Path(d).resolve()
        files = {"IMG_20240105_123456.jpg": b"photo", "invoice_acme (1).pdf": b"inv", "my-trip-notes.md": b"notes",
                 "Screenshot 2024-03-02 at 10.11.12.png": b"shot", "a.txt": b"same", "b.txt": b"same",
                 "desktop.ini": b"x"}
        for name, data in files.items():
            (r / name).write_bytes(data)
        (r / "Images").mkdir()
        (r / "Images" / "2024-01-05 Photo.jpg").write_bytes(b"old")
        listing = lambda: {p.relative_to(r).as_posix() for p in r.rglob("*") if p.is_file() and STATE_DIR not in p.parts}
        before = listing()
        items = build_plan(r, {"rename": True, "date": True, "year": False, "recurse": False, "dupes": True, "ai": None})
        assert apply_plan(r, items) == 6, [(i["src"].name, i["status"], i["note"]) for i in items]
        after = listing()
        assert len(after) == len(before), after  # nothing lost, nothing overwritten
        assert (r / "Images/2024-01-05 Photo.jpg").read_bytes() == b"old"
        assert {"Images/2024-01-05 Photo (2).jpg", "Screenshots/2024-03-02 Screenshot.png", "desktop.ini"} <= after, after
        assert any(p.startswith("Finance/") and p.endswith(" Invoice Acme.pdf") for p in after), after
        assert any(p.startswith("Documents/") and p.endswith(" My Trip Notes.md") for p in after), after
        assert sum(p.startswith("Duplicates/") for p in after) == 1, after
        assert write_report(r, items).exists()
        assert undo_last(r) == "Put back 6 files." and listing() == before, listing()
    print("selftest ok")


if __name__ == "__main__":
    selftest() if "--selftest" in sys.argv else run_app()
