**Talk to your data.** Connect a database or drop in an Excel file, ask in plain English, and get the answer with a chart. DataMyna is a free desktop app that runs on your computer, with your own AI key or a local model.

## New in 1.2.0

- **Quality:** vote on each answer with a thumb up or down. A new page lists the answers that need attention, and you can correct their query.
- **Verified questions:** keep questions with a query that you trust. Similar questions follow it, and you can test whether the AI still answers them right. The app says how many AI requests a test takes before it starts.
- **Linux:** the app opens on Ubuntu 20.04, and the `.deb` installs two libraries that were missing on a minimal Ubuntu.

**Who should update:** everyone on Linux for whom 1.0.0 did not open. On macOS and Windows, update if you want the Quality page. Your chats, data sources and keys stay. Close DataMyna before you install the new version.


## What it does

- Ask questions about PostgreSQL, MySQL, MariaDB, SQL Server and MongoDB, and about CSV, Excel (.xlsx) and JSON files. Two or three sources can be in one question.
- Every answer shows its query, so you can check it. Investigate runs several queries, for causes, comparisons and predictions.
- An SQL Editor with every database your login can open, saved queries, history, export, and changes that you confirm first. The AI can only read.
- AI from Anthropic, OpenAI, Google Gemini, DeepSeek, Mistral, or a local server such as Ollama or LM Studio.

The [changelog](https://github.com/XenoraAI/data-myna/blob/main/CHANGELOG.md) has the whole list.

## Which file

| System | File |
|---|---|
| Mac with Apple silicon (M1 or newer) | the one that ends in `mac-arm64.dmg` |
| Mac with Intel | `mac-x64.dmg` |
| Windows, 64-bit | `win-x64.exe` |
| Ubuntu 20.04, Debian 12 and newer, 64-bit Intel or AMD | `linux-amd64.deb` |
| Other Linux, 64-bit Intel or AMD | `linux-x86_64.AppImage` |

GitHub shows a SHA-256 checksum next to each file below.

## The first start

The installers are not signed with a paid certificate, so your system warns you once for each version.

- **macOS:** drag DataMyna to Applications and open it. When macOS stops it, choose **Done**. Then open **System Settings**, **Privacy & Security**, scroll to **Security** and choose **Open Anyway**. macOS may also ask about "DataMyna Safe Storage", where the key to your saved passwords is kept: type the password you use to log in to your Mac and choose **Always Allow**.
- **Windows:** choose **More info**, then **Run anyway**.
- **Linux:** `sudo apt install ./` and the name of the `.deb`, or `chmod +x` for the AppImage. Some systems also need the FUSE 2 library for AppImages.

## Known limits

- AI can be wrong. Check the query before you rely on a number.
- An answer shows at most 5,000 rows. An export from the SQL Editor has all of them.
- Questions about several sources work in Quick only, with up to 500,000 rows from each.
- MongoDB can be read, not changed. Investigate and predictions do not work with it yet.
- There is no version for Linux on ARM processors.
- The version for Mac with Intel passed the automatic tests, but nobody has tried it on a real Intel Mac yet. If it stops when you choose or save a file, please open an issue.
- The app does not look for new versions. Watch this page's releases to hear of them.

Problems and ideas: [open an issue](https://github.com/XenoraAI/data-myna/issues/new/choose).
