<img src="build/icon.png" width="112" alt="">

# DataMyna NL-SQL Tool

[![CI](https://github.com/XenoraAI/data-myna/actions/workflows/ci.yml/badge.svg)](https://github.com/XenoraAI/data-myna/actions/workflows/ci.yml)

**Talk to your data.** Connect a database or drop in an Excel file, ask in plain English, and get the answer with a chart.

DataMyna is a free, open-source desktop app for macOS, Windows and Linux.

- Your answers sit in databases and Excel files. Getting them out takes formulas, SQL or someone else's time.
- Ask in plain English, and get the answer, a chart and the rows.
- Explain once what "revenue" or "active customer" means, and every answer uses it.
- See how each answer was made, so you can check it.
- It runs on your computer, with your own AI key. No server, no DataMyna account.

> A community project, not affiliated with or endorsed by the makers of the databases and AI services it connects to.

<picture><source srcset="docs/screenshots/excel-and-database-dark.webp" media="(prefers-color-scheme: dark)"><img src="docs/screenshots/excel-and-database.webp" alt="Revenue from a database next to targets from an Excel file, in one answer"></picture>

<picture><source srcset="docs/screenshots/sql-editor-dark.webp" media="(prefers-color-scheme: dark)"><img src="docs/screenshots/sql-editor.webp" alt="The SQL Editor"></picture>

## What it does

- **Ask.** Type a question and get an answer, a chart, a table and the SQL behind it. *Investigate* runs several queries, for questions about causes and comparisons. Ask for a prediction, and a statistical method on your computer works it out from your past months, with its likely range and how far off it usually was.
- **Several sources in one question.** Ask about two or three together, such as SQL Server and an Excel file. The rows are matched on your computer.
- **Several schemas in one database.** Tick which ones a chat may use before its first question. The AI gets to know only their tables, and each answer says which schemas it read.
- **Business terms.** Say in plain words what "active employee" or "net revenue" means for you, and the AI follows it in every answer. It can suggest terms from your tables, and you decide which ones to keep.
- **Quality.** Vote on answers, see which ones need attention, and correct them. Keep verified questions that similar questions follow, and test whether the AI still answers them right.
- **SQL Editor.** Every database and schema your login can open, with saved queries, history, query plans and export. AI can write or fix a query; you press Run.
- **Change data yourself.** Add, edit and delete rows in the SQL Editor, and confirm every change first. This also works for loaded Excel, CSV and JSON files: the changes go to DataMyna's copy, never to the file. Turn on *Read-only* for a database that must not change. The AI can only read, always.
- **Terminal.** Your own shell in a panel at the bottom of the window.

The [guide](docs/guide.html) explains each of these step by step. It is a web page: open `docs/index.html` in a browser.

| | |
|---|---|
| **Databases** | PostgreSQL, MySQL, MariaDB, SQL Server, MongoDB |
| **Files** | CSV, Excel (.xlsx), JSON. Files with the same columns can fill one table |
| **AI** | Anthropic, OpenAI, Google Gemini, DeepSeek, Mistral, or a local server such as Ollama or LM Studio |

## Download

Installers for macOS (Apple silicon and Intel), Windows and Linux (`.deb` and `.AppImage`) are on the [release page](https://github.com/XenoraAI/data-myna/releases). If there is none for your system yet, [run it from source](#run-it-from-source).

### The first start: Open Anyway, Run anyway

The installers are not signed with a paid certificate, so your system warns you. Only continue with a file from [this project's own release page](https://github.com/XenoraAI/data-myna/releases). GitHub shows a SHA-256 checksum next to each file there, so you can compare it with your download.

**macOS**

1. Drag DataMyna to Applications and open it. When macOS stops it, choose **Done**.
2. Open **System Settings**, then **Privacy & Security**, and scroll down to **Security**.
3. Next to the line about DataMyna, choose **Open Anyway**. The button is there for about an hour after you tried to open the app.
4. Confirm, and enter your Mac password. You do this once for each version you download.

<img src="docs/approve-app.webp" width="640" alt="Privacy &amp; Security in the macOS System Settings. Under Security, a line says that an app was blocked to protect your Mac, with the button Open Anyway.">

*This picture shows another app, Weavit UI. For DataMyna the window looks the same, with its own name.*

**Windows:** when "Windows protected your PC" appears, choose **More info**, then **Run anyway**. On a company computer, or with Smart App Control turned on, Windows may not offer this. Please do not turn that protection off for this app.

**Linux:** there is no warning. Install the `.deb` with `sudo apt install ./DataMyna-…-linux-amd64.deb`, or make the AppImage executable with `chmod +x` and open it. Some systems also need the FUSE 2 library for AppImages.

## Run it from source

You need [Node.js](https://nodejs.org) 22.12 or newer and [Python](https://www.python.org/downloads/) 3.11 to 3.14. On Linux also a C++ compiler and `make`, for the terminal (Debian and Ubuntu: `sudo apt install build-essential python3-venv`).

Check with `node --version`. If you use nvm, run `nvm install` in the project folder: it installs and selects the right version for this terminal window.

```sh
git clone https://github.com/XenoraAI/data-myna.git
cd data-myna
npm run setup   # installs the packages and prepares the Python engine, a few minutes
npm run dev     # starts the app, and reloads it as you edit; the first start downloads Electron
```

In the app, add an AI key or a local AI server, then add a data source or choose "Try it with sample data". A new data source has three steps: its connection or files, its tables and what they mean, and how to answer. Only the first, and one selected table, are needed; the same places are in its settings.

## Build the installer

```sh
npm run pack    # writes the installer to release/
```

First close the app and stop `npm run dev`: the build writes to the same folders. The installed app and `npm run dev` share one data folder, and only one of them runs at a time.

Build on the system you build for: macOS makes a `.dmg` and `.zip`, Windows an `.exe`, Linux an `.AppImage` and `.deb`. A Linux build only starts on systems that are as new as yours, or newer. The installers on the release page are built [on an old system in Docker](scripts/linux.Dockerfile). A build you made yourself opens without a warning. [RELEASING.md](RELEASING.md) says how a release is made.

## Your data

- Chats, votes, connections, saved queries and loaded files are stored only on your computer, in the folder shown in Settings.
- API keys and database passwords are encrypted. The encryption key is kept in the system's keychain (macOS Keychain, Windows DPAPI, or the Linux keyring; without a Linux keyring the app says so in Settings).
- AI only ever reads. Every query passes a read-only check and runs in a read-only transaction where the database has one. A database login that can only read is still the best protection.
- Your AI provider receives your questions, the names and descriptions of your tables and columns, some sample values, and the first rows of a result. It gets nothing until you ask. With an AI server on your own computer nothing leaves it. The guide lists [what is sent when](docs/guide.html#privacy).
- Personal data is treated like any other data: names, email addresses or salaries in your tables can be among the sample values and rows that your AI provider receives. If a column must not go there, open the data source, then Tables and context, the table, and More beside the column. Under "Keep from the AI" choose its values (the AI can still count and filter by it) or all of it. Or use a local model.
- If a data source is set to a local model, or its provider was removed, nothing about it goes to another provider before you agree.
- There is no telemetry.

## Known limits

- AI can write a wrong query. The app shows the SQL of every answer, so check it before you rely on a number.
- A table or chart shows at most 5,000 rows, and says so when an answer was cut.
- A question about several sources works in Quick mode, with two or three sources.
- MongoDB can be read, not changed. Questions and predictions work with it, Investigate does not yet. Without a database name, a data source has every database that the user may read, but one query reads collections of one database only.

The [guide](docs/guide.html#limits) has the full list.

## How it is built

An Electron window (`electron/`, `src/`) starts a Python engine (`engine/`) and talks to it over `127.0.0.1` with a token that changes at every start. App data is in SQLite. Files are loaded into DuckDB.

## Contributing

Contributions are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md) and the [code of conduct](CODE_OF_CONDUCT.md). Found a security problem? See [SECURITY.md](SECURITY.md). What changed is in [CHANGELOG.md](CHANGELOG.md).

## License

[Apache License 2.0](LICENSE). Database and AI provider names and logos are trademarks of their owners; see [NOTICE](NOTICE).
