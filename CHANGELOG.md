# Changelog

Versions follow [semver](https://semver.org).

## 1.3.0, 2026-12-26

This version also brings what 1.2.0 below has: the Quality page, and the fixes for Linux.

### Personal data

- Personal data is no longer held back. Before, the app marked columns with names such as `email`, `phone` or `salary` by itself, showed `***` in answers or refused the query. Now they are like any other column, in answers, charts, Investigate, tests of verified questions and questions about several sources.
- The marks that the app made in your data sources are removed once, at the first start. The rest of the Business context stays as it is, and a copy of the app's data is made first. If you had set the same mark yourself, set it again: the saved data does not tell the two apart. Other marks that you made stay.
- With a cloud AI provider, personal data can now be among the sample values and the first rows of a result that it gets. With a model on your own computer, nothing leaves it.
- You can still keep a column from the AI: open its table under Tables and context, then More beside the column.
- Old chats keep the `***` they were saved with. Ask again to see the values.

### Data sources

- A click on a data source no longer leads straight to its settings. You choose: New question, SQL Editor or Settings. The name of the data source above a chat asks the same.
- In the settings of a database, Connection is the first tab.
- Adding a data source has the same steps as its settings, in the same order: Connection (or Files), Tables and context, Answers. A row of steps shows where you are, Back keeps what you did, and Finish is there from the second step on. Then you choose: New question, SQL Editor or Settings.
- While you add a database you can also use Test, "Choose from the server" and Read-only. A password that you typed is not lost without a question.
- A new data source is saved as soon as its connection works or its files are loaded. If you stop there, it stays in the list as "Not finished yet", or Cancel removes it.
- Nothing is sent to the AI while you add a data source, unless you press "Describe with AI". Before, that was switched on.
- Changing a data source to another database no longer leaves the old one behind. The tables are read again at once, and the app asks you to select some. Descriptions stay for tables that both databases have with the same columns. The rest is no longer used or sent to the AI, comes back when you change back, and the app asks first. Until tables are selected, questions are paused.
- Passwords, connection strings and API keys have an eye button that shows what you typed.
- A CA certificate that you paste is now checked with "Use it if the server offers it" too, for every kind of database. Before, that option did not look at it.
- Fields no longer says that a password is saved when only a connection string is.
- A table that changed before you save the connection, or before you come back to an earlier database, is noticed as with Refresh: new columns are used, and what names a column that is gone is kept and shown under "Needs attention". Before, new columns could stay unknown, and a verified question could disappear without a word.

### Tables, context and business terms

- Tables and context, one place for what used to be two tabs: select a table, and say right there what it holds and what its columns mean. A box at the top always says what to do next. The text (YAML) is still there, under "Edit as text".
- Business terms, a form for what used to be only text: what your words mean, rules for every question, and other names for values. The tab shows how many there are. A term needs only plain words, such as "Active employee: has no leaving date". A calculation is optional. The AI gets the terms in Quick, Investigate, predictions, Ask AI and questions about several sources.
- When your tables are described, the box at the top leads to the terms, with an example. Skip it, and it goes on to your first question.
- "Suggest with AI" proposes up to 8 terms with 1 AI request. It says before what it sends, and sends no rows. The app checks each calculation on your database first and leaves out what does not work. Nothing is used before you accept it and save.
- Under an answer that calculates something: "Not how you calculate it? Set the term", and then "Ask again with this term". An answer that used a term names it.
- Comments that you wrote in the text stay when you use the form; if one cannot stay, the app asks first.
- One "Save changes" for tables and descriptions. The app asks before you leave with something unsaved, and does not overwrite what was changed somewhere else meanwhile.
- "Describe with AI" also works for one table, says before how many AI requests it takes, and does all selected tables in one go, 40 with each request.
- What you wrote about a table is kept when you unselect it, and comes back when you select it again. The AI does not get it in between.
- The Instructions box on the Answers tab shows examples of what to write, and "Insert examples" puts them in the box to edit.
- Refresh, a new button above the list of tables: it shows when the list was last read, and says which tables and columns are new or gone. The AI no longer gets tables, columns or verified questions that no longer fit the database.
- Where you select tables, the app now says what that is for: the AI uses only the selected ones to answer questions. If it has no answer and some tables are not selected, the chat says so.
- Where you select tables, they are a tree: each schema (in MySQL, MariaDB and MongoDB each database) with its tables under it. A click opens or closes it, its checkbox selects all its tables, and it shows how many are selected. Those with selected tables come first and are open.
- All or Selected, above the tables, shows every table or only the selected ones. The search also finds schemas, says how many match, and the checkbox of a schema then selects only its matches.

### Several schemas in one data source

- Several schemas (in MongoDB: databases) in one data source: before the first question of a chat you tick which ones it may use, and confirm. Nothing goes to the AI before that. The AI gets only the tables of these schemas, and a query on any other is refused, in Quick, Investigate, predictions, suggested questions and questions about several sources. You can change the choice at any time.
- With more than one schema ticked, a note says what helps: how many tables are not described, which schemas nothing links, and which table names exist more than once. It leads to the tables that are not described.
- Ask AI in the SQL Editor asks the same once per query tab. For "Fix with AI", the schemas in the query count as chosen. "Explain with AI" sends only the query.
- If a chosen schema no longer has selected tables, the chat asks again. A new schema is named, and not used until you tick it.
- Under an answer, "Used" names the schemas that its queries really read. If there is no answer and only some schemas were searched, "Ask all schemas" asks again with all.
- Tables and context suggests links between columns of different schemas that look like the same thing, such as `customer_id`. Nothing is linked until you say so. "Not described" shows only the tables that still need a description.

### Files

- Adding files: the page says how to choose several at once, and says so when a file is already in the list. Before, choosing it again did nothing and gave no reason. A double click on "Choose files" no longer asks for a second file window.
- Files that you add after going back to the first step are loaded with Continue. Before, only the button "Load" kept them, and Continue threw them away without a word. In the settings, leaving with files that are not loaded yet asks first.
- Several files can fill one table. When files have the same columns as each other, or as a table that is already there, the app asks once for each group and you tick the files that go in. Nothing is joined unless you choose it. The order of the columns, capital letters and spaces do not matter; a file with other columns always gets a table of its own.
- A value that does not fit the column it would go into is named, with its row, and then nothing is loaded. A column of whole numbers becomes decimals, or dates become dates with a time, when no value changes by that. The app warns when the rows of a file would be there twice.
- Each file has a "Table name" that you can change before it is loaded, also in the settings of a data source. A new file no longer replaces a table just because it has the same name: that has its own tick box.
- "Load the files again" makes such a table from all of its files, and removing it removes the rows of all of them.

### MongoDB

- MongoDB: the database name is optional. Without one, in the fields or in the connection string, a data source has the collections of every database that the user may read, grouped by database. With one, it keeps to that database, as before. Saved data sources stay as they are; to change one, clear its Database field, or paste a connection string without a name.
- MongoDB: a connection string that ends in `/admin` only says where to sign in, so the data source has every database that the user may read. A saved one gets them when you press Refresh or save its connection, and keeps its selection. To use only the database `admin`, choose it with "Choose from the server".
- MongoDB: with more than 60 collections, the app first reads only their names, and the fields when you select or open a collection.
- MongoDB: an IPv6 address such as `::1` works as the host, and the test of a connection to `localhost` names the address that is really used.
- MongoDB: when signing in fails, the app says in plain words what to check: a wrong user or password, special characters in a connection string, the sign-in database, or the IP access list of Atlas.
- MongoDB: predictions work, in Quick. The app itself looks at how a date is stored: as a date, as text or as a number. If text such as 03/04/2026 does not show whether the day or the month is first, it asks instead of guessing. Documents without a readable date are counted and named.
- MongoDB: in a prediction, a list inside a document (the items of an order) does not count the document twice.
- MongoDB: Investigate says that it does not work there yet, with a button that asks the same question in Quick. A query that takes too long says what to do.
- MongoDB: a server without encryption (TLS) now also connects with Fields. "Use it if the server offers it" does what it says: it asks the server first, and goes without only if the server has none. A certificate that cannot be checked is an error, never an unencrypted connection. "Always" now also counts for a connection string.
- The connection test of MongoDB says whether the connection is encrypted. When encryption is the problem, the app says which option to change, for every kind of database.

### Predictions

- Predictions: the likely range now holds as often as it says, about 8 of 10 times. Before, it was too narrow. It comes from how far off the same method was on your past months.
- Predictions: one unusual month, months without data, or data that ended a while ago no longer spoil a forecast. "The same months of last year" and "a typical month" are now among the methods that are compared.
- Predictions: averages are not added up, percentages stay within 0 to 100, losses can be forecast too, and you can ask up to 24 months ahead.
- Predictions: below the chart you see each month with its estimate and range, the method, the months it rests on, and how far off it usually was. A poor forecast is called poor. The CSV file has the forecast too.
- Predictions: the chart no longer shows the month that is still running twice. If the text names a figure that was not calculated, or no forecast could be made, the answer says so.

### Also new

- Counts no longer look like money: "Total tenants" is 2, not $2. Only a column that is clearly an amount gets the currency, in figures, tables and charts.
- In the SQL Editor, a new query no longer starts on a data source that was deleted.

### If you go back to an older version

- A term without a calculation stays, and questions work. But an older version asks for a calculation before it saves the Business context of that data source.
- Older versions know only one file for each table. If several files fill one table, do not load the files again there: only the rows of the last file would stay.

## 1.2.0

Not released on its own. All of it is in 1.3.0.

- Quality, a new page: answers that need attention, and your verified questions, for all data sources or one.
- Thumb up and thumb down below each answer, with a reason and a note. They stay on your computer. They take the place of "Mark as correct": after a thumb up, choose "Save as a verified question".
- Correct a wrong answer: change its query, look at the rows, and save it as a verified question. Or add a hint to the Business context.
- Edit, remove and test verified questions. A test asks the AI again without showing it your query, and compares both results. The app says how many AI requests that takes before it starts.
- After a thumb down, the same question is answered anew, not from memory.
- Data from version 1.0.0 opens as it is, and version 1.0.0 can still open it afterwards.
- Linux: DataMyna opens on Ubuntu 20.04. There, version 1.0.0 stopped with "A JavaScript error occurred in the main process".
- Linux: the `.deb` also installs the libraries `libgbm1` and `libasound2`. On a minimal Ubuntu without them, version 1.0.0 was installed but did not open.

## 1.0.0, 2026-12-24

The first version.

- Ask in plain English, in Quick or Investigate mode, with answers, charts, tables, forecasts and the SQL behind them.
- Questions about two or three data sources together. Confirmed matches are kept in the Business context of both sources.
- Data sources: PostgreSQL, MySQL, MariaDB, SQL Server, MongoDB, and CSV, Excel and JSON files.
- AI providers: Anthropic, OpenAI, Google Gemini, DeepSeek, Mistral, or a local server. A source set to a local model never moves to a cloud model unasked.
- "Describe with AI" writes descriptions of tables and columns, and leaves your own text alone.
- SQL Editor with all databases and schemas of the login, query tabs, saved queries, history, export and query plans.
- Add, edit and delete data in the SQL Editor (PostgreSQL, MySQL, MariaDB, SQL Server, and the tables of loaded files). Every change is confirmed first. "Read-only" protects a database, such as a live one.
- Loaded CSV, Excel and JSON files are a full SQL database in the SQL Editor: edit rows, make tables and views, and use them in questions. The files themselves never change. Loading a file again asks before it replaces your changes, and can be undone once.
- Ask AI can only read, whatever that switch says.
- Personal data: the engine keeps columns marked `exclude` out of every query of the AI, and replaces values of columns marked `mask` by `***` before the AI, an answer, the history or a log gets them.
- New question sends nothing. It shows questions made from the names of your tables; "Suggest questions with AI" asks the AI when you click it.
- Requests go only to the providers' own addresses or the one in Settings. Variables of the shell have no effect.
- Removing a provider does not move its data sources to another one: the app asks first.
- An own AI server on another computer needs your agreement, and `https://` when it is on the internet.
- Error messages of a database go to the AI without the values in them.
- The app checks its own database at the start, keeps the first and the newest copy of each of the last three days, and offers the last good one when the file is damaged.
- The query history keeps the last 2,000 queries of each data source.
- Setup, start and build stop with a plain message when Node.js is too old.
- Stop ends the request to the AI and the query on the server.
- Terminal: your own shell in a panel inside the app.
- A website with a guide, in `docs/`.
- Run from source on macOS, the app shows its own name in the Dock, the menu bar and the app switcher.
- When the system's keychain refuses access, the app opens all the same. A bar says that saved keys and passwords are off, and "Try again" asks once more. Nothing is saved unencrypted, and nothing saved is lost.
