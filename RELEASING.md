# Releasing

1. Set the new `version` in `package.json` ([semver](https://semver.org)), run `npm install --package-lock-only`, add the section to `CHANGELOG.md`, with the date, and write [the release notes](.github/release-notes.md).
2. Merge that to `main`. The [release workflow](.github/workflows/release.yml) builds the installers for macOS (Apple silicon and Intel), Windows and Linux. The Linux installers are built [on an old system in Docker](scripts/linux.Dockerfile), and the `.deb` is [installed and opened](scripts/check-deb.sh) on clean Ubuntu systems. Each build also walks through the packaged app.
3. When all of that and [CI](.github/workflows/ci.yml) have passed on that commit, the workflow makes a draft release. If something failed, there is none: start the failed job again, or merge a fix. A job that is cancelled after 15 minutes without a single step got no machine from GitHub, which happens with macOS on Apple silicon: choose **Re-run failed jobs**, if need be at another time of day.
4. Open the draft under **Releases**, check that all installers are there, read the notes and publish it. GitHub makes the tag then. Nothing is published without you.
5. Then update [the website](#the-website).

A merge that does not change the version builds and tests the installers too, but makes no release. If a draft of the version is there already, a merge leaves it as it is. To put newer installers into it, open **Release** in the **Actions** tab, choose **Run workflow** on `main` and tick **Make a draft release of this version**. That also makes a draft that is missing. Its notes stay as they are.

Pushing a tag such as `v1.0.0` by hand works too; it must match `package.json`, and CI must have passed on its commit. If you made the release on GitHub first, the installers are added to it once they pass their tests. A published release that has files is never changed. To try the installers without a release, start the workflow on any branch without the tick: they are attached to that run.

The app ID (`appId` in `package.json`) and the app's name (`src/lib/name.ts`) must not change after the first release: the system uses them to find the user's data and key.

## What must pass before a merge

The check **All checks** of a pull request is green when everything in [CI](.github/workflows/ci.yml) is: the tests, the scan for secrets, and the installers for Linux and Windows, built and opened. A pull request that changes packaging also builds the one for a Mac with Intel. Apple silicon is only built after the merge, because GitHub often has no such machine free. To try it before, start **Release** on the branch without the tick.

The repository requires that one check, under **Settings**, **Rules**, **Rulesets**. Do not require the others: some are left out on purpose. A pull request can change its own checks, so read what it changes under `.github/` and `scripts/` before you merge.

## The website

`docs/` is a small website: plain HTML and CSS, no build step. To see it, open `docs/index.html` in a browser.

To publish it with GitHub Pages, choose **Settings**, **Pages**, **Deploy from a branch**, then `main` and `/docs`. Every push to `main` that changes the folder then updates the site. The pages expect the address `https://xenoraai.github.io/data-myna/`. If it becomes another one, replace it in the head of each page and in `sitemap.xml`: `grep -rl xenoraai.github.io docs` lists the files.

To let Google find it, add that address as a property in [Search Console](https://search.google.com/search-console) and submit `sitemap.xml` there. There is no `robots.txt`: search engines read it only at the root of a host, so it would do nothing in a project site.

Every push to `main` puts `docs/` online, but a release is only public when you publish it. So keep texts about a new version on a branch of their own, and merge it after that. After you publish a release, put its version into `RELEASE` at the top of `docs/site.js`. The Download part then links to its files. While `RELEASE` is empty, the site says that there is no installer yet.

## Signing

The installers are not signed with a paid certificate. macOS builds get an ad-hoc signature (`"identity": "-"`), without which Apple silicon refuses to start them. To sign, give electron-builder a certificate through encrypted repository secrets ([how](https://www.electron.build/code-signing)). Never put one in the repository.
