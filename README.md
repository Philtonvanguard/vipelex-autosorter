# AutoSorter

A private file organizer. Windows build included; the source runs anywhere Python and tkinter do. Point it at a messy folder (Downloads, Desktop, an old drive), preview the plan, then sort everything into clean folders with readable names. Nothing leaves your computer unless you connect your own AI model.

Built by Vipelex LLC. Free to download at [blog.vipelex.com/projects](https://blog.vipelex.com/projects/).

## What it does

- Sorts files into Images, Screenshots, Videos, Audio, Documents, PDFs, Spreadsheets, Presentations, Ebooks, Archives, Installers, Code, Design, Fonts, Finance and Other.
- Cleans up messy names and adds the date, for example `IMG_20240318_101112.jpg` becomes `2024-03-18 Photo.jpg`. With your own AI model it can name documents from what is inside them.
- Finds exact duplicates by content hash and sets them aside in a Duplicates folder.
- Shows a full preview first. You can filter it, drop any row you want left alone, and only then apply.
- Undo puts the last batch back exactly where it came from.
- Writes an HTML report of every move.
- Search tab finds files by name, category, or words inside documents.
- Optional AI naming with your own model through any OpenAI-compatible server (Ollama, LM Studio, Jan, llama.cpp). It asks before it sends anything to an address that is not on your computer.

## Safety rules it follows

- It refuses to sort system folders, drive roots and your home folder itself.
- It never pulls files out of code projects (folders with `.git`, `package.json`, `pyproject.toml` and similar), and it skips hidden files, shortcuts and unfinished downloads.
- It never deletes. Duplicates are moved, not removed.
- Undo logs and reports live in a hidden `.autosorter` folder inside the folder you sorted.

## Run it

Windows: download `AutoSorter.exe` and double-click it. It is not code-signed yet, so SmartScreen may warn you. Choose More info, then Run anyway.

From source (Python 3.10 or newer, standard library only):

```
python autosorter.py
```

## Use your own AI model (optional)

1. Install [Ollama](https://ollama.com) and run `ollama pull llama3.2`.
2. In AutoSorter, tick "Use my own AI model for names".
3. Leave the address as `http://localhost:11434/v1` and the model as `llama3.2`, or point it at LM Studio (`http://localhost:1234/v1`).

No API key is needed for a model on your own computer.

## Check and build

```
python autosorter.py --selftest      # exits 0 when every safety check passes
pip install pyinstaller
pyinstaller --onefile --windowed --name AutoSorter autosorter.py
```

The packaged exe accepts the same `--selftest` flag.

## Status

Working and in daily use. Planned: code signing for the Windows build, and macOS and Linux packages.
