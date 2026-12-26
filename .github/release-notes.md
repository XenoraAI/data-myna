**Talk to your data.** Connect a database or drop in an Excel file, ask in plain English, and get the answer with a chart. DataMyna is a free desktop app that runs on your computer, with your own AI key or a local model.

## Please read first: personal data

Version 1.0.0 looked for columns such as `email`, `phone` or `salary` by their names, and kept their values from the AI. **This version does not.** Personal data is treated like any other data:

- With a cloud AI provider, names, addresses or salaries from your tables can be among the sample values and the first rows of a result that the provider gets.
- With a model on your own computer, nothing leaves it.
- To keep a column from the AI, open the data source, then **Tables and context**, the table, and **More** beside the column.
- The marks that version 1.0.0 made by itself are removed once, at the first start. If you had set the same mark yourself, set it again.

## New in 1.3.0

- **Tables and context, in one place:** select a table and say right there what it holds and what its columns mean. A box at the top says what to do next.
- **Business terms:** say in plain words what "active employee" or "net revenue" means for you. The AI can suggest terms, and you decide which ones to keep. An answer names the terms it used.
- **Quality:** vote on answers, see which ones need attention, correct them, and keep verified questions that similar questions follow. Test whether the AI still answers them right.
- **Several schemas in one database:** tick which ones a chat may use. The AI gets only their tables.
- **Files:** add several at once, and more of them later. Files with the same columns can fill one table, if you say so. Every file has a table name that you can change.
- **MongoDB:** the database name is optional, and a data source can have all databases that you may read. Predictions work, and so do servers without encryption.
- **Predictions:** the likely range now holds as often as it says, one unusual month no longer spoils a forecast, and you see how far off the method usually was.
- **Changing to another database:** the tables are read again, your descriptions are kept where they still fit, and nothing of the old database goes to the AI.
- **Linux:** the app opens on Ubuntu 20.04, and the `.deb` installs two libraries that were missing on a minimal Ubuntu.

There was no release 1.2.0; its changes are in this one.

**Who should update:** everyone. Your chats, data sources and keys stay. Close DataMyna before you install the new version.

**Good to know**

- Old chats keep the `***` they were saved with. Ask again to see the values.
- Coming back to an older version: it reads your data. But if several files fill one table, do not choose **Load the files again** there, or only the rows of the last file stay. It also asks for a calculation for each business term before it saves the Business context.

## What it does

- Ask questions about PostgreSQL, MySQL, MariaDB, SQL Server and MongoDB, and about CSV, Excel (.xlsx) and JSON files. Two or three sources can be in one question.
- Every answer shows its query, so you can check it. Investigate runs several queries, for causes and comparisons. Predictions come from a statistical method on your computer, not from the AI.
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
- MongoDB can be read, not changed. Investigate does not work with it yet, and one query reads collections of one database only.
- There is no version for Linux on ARM processors.
- The version for Mac with Intel passed the automatic tests, but nobody has tried it on a real Intel Mac yet. If it stops when you choose or save a file, please open an issue.
- The app does not look for new versions. Watch this page's releases to hear of them.

Problems and ideas: [open an issue](https://github.com/XenoraAI/data-myna/issues/new/choose).
