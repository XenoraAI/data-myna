# Security

Please report a vulnerability privately: open the repository's [**Security** tab](https://github.com/XenoraAI/data-myna/security) on GitHub and choose **Report a vulnerability**. Only the maintainers can read it. Say what can happen, how to repeat it, and the version and system. Do not open a public issue. We aim to answer within a week. Fixes go into the newest version.

Of most interest:

- a query from the AI that changes data, whatever the settings are
- a change from the SQL Editor in a database that is set to Read-only, also when a statement in another database names it, or without the person confirming those exact statements
- a query that reads files or other systems through the database
- a statement on loaded files that reaches anything but that data source's own database: another source, the app's data, a file or the network
- a question about several data sources that reads anything but their chosen tables, writes the fetched rows to disk, or sends them to the AI provider beyond the final result
- a value of a column that a person marked `pii: exclude` or `pii: mask` that reaches the AI, an answer, the history or a log through a query of the AI. Known and accepted: with a masked column the AI can filter and count, and so learn whether rows match a condition. Without a mark, the AI provider gets personal data like any other: DataMyna does not look for it
- a request to an AI provider that goes to another address than the provider's own or the one in Settings, or that contains data before the person asked for something
- API keys or passwords that leave the app, or can be read from its files without the system's keychain
- a web page or another program on the same computer that can reach the local engine without its token
- anything that makes the app start a shell, or type into one, without the person doing it
- a file or database content that runs code or script in the app
