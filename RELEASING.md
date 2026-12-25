# Releasing

1. Set the new `version` in `package.json` ([semver](https://semver.org)), run `npm install --package-lock-only`, add the section to `CHANGELOG.md`, with the date, and write [the release notes](.github/release-notes.md).
2. Merge that to `main` and wait until [CI](.github/workflows/ci.yml) has passed on that commit. A push to `main` releases nothing; it only [builds the installers and tests them](.github/workflows/package.yml).
3. In the **Actions** tab, open **Release**, choose **Run workflow** on `main` and tick **Make a draft release of this version**. The [release workflow](.github/workflows/release.yml) stops if CI did not pass on exactly this commit, or if the version has a tag already. Then it builds the installers for macOS (Apple silicon and Intel), Windows and Linux.
4. The Linux installers are built [on an old system in Docker](scripts/linux.Dockerfile), and the `.deb` is [installed and opened](scripts/check-deb.sh) on clean Ubuntu systems. Each build also walks through the packaged app. If one fails, there is no draft release: fix it, or start the failed job again.
5. Open the draft under **Releases**, check that all installers are there, read the notes and publish it. GitHub makes the tag then.

Pushing a tag such as `v1.0.0` by hand instead of step 3 works too; it must match `package.json`, and CI must have passed on its commit. If you made the release on GitHub first, the installers are added to it once they pass their tests. To try the installers without a release, start the workflow without the tick: they are attached to that run.

The app ID (`appId` in `package.json`) and the app's name (`src/lib/name.ts`) must not change after the first release: the system uses them to find the user's data and key.

## The website

`docs/` is a small website: plain HTML and CSS, no build step. To see it, open `docs/index.html` in a browser.

To publish it with GitHub Pages, choose **Settings**, **Pages**, **Deploy from a branch**, then `main` and `/docs`. Every push to `main` that changes the folder then updates the site. The pages expect the address `https://xenoraai.github.io/data-myna/`. If it becomes another one, replace it in the head of each page and in `sitemap.xml`: `grep -rl xenoraai.github.io docs` lists the files.

To let Google find it, add that address as a property in [Search Console](https://search.google.com/search-console) and submit `sitemap.xml` there. There is no `robots.txt`: search engines read it only at the root of a host, so it would do nothing in a project site.

After you publish a release, put its version into `RELEASE` at the top of `docs/site.js`. The Download part then links to its files. While `RELEASE` is empty, the site says that there is no installer yet.

## Signing

The installers are not signed with a paid certificate. macOS builds get an ad-hoc signature (`"identity": "-"`), without which Apple silicon refuses to start them. To sign, give electron-builder a certificate through encrypted repository secrets ([how](https://www.electron.build/code-signing)). Never put one in the repository.
