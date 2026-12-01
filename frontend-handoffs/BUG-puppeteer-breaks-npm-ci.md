# The deploy breaks on `npm ci` — puppeteer downloads Chrome

## What happened

```bash
npm ci
...
npm ERR! code 1
npm ERR! path /opt/sakr/Sakr-Frontend-Latest/node_modules/puppeteer
npm ERR! command sh -c node install.mjs
npm ERR! Error: ERROR: Failed to set up chrome v150.0.7871.24!
  [cause] The browser folder (/root/.cache/puppeteer/chrome/linux-150.0.7871.24) exists
          but the executable (.../chrome-linux64/chrome) is missing
npm ERR! command sh -c node install.mjs
```

`npm ci` aborts, `node_modules/.bin/vite` is never installed, and the next
command fails with `sh: 1: vite: not found`.

## Why

`puppeteer` is a **devDependency that nothing in `src/` uses** — it is not
needed to build the app. Its `postinstall` downloads a Chrome build, and on
this server the download fails (the cache folder exists but the executable
does not — a half-finished download from an earlier attempt).

## The fix on the server (works right now)

```bash
cd /opt/sakr/Sakr-Frontend-Latest
PUPPETEER_SKIP_DOWNLOAD=true npm ci
npm run build
```

`PUPPETEER_SKIP_DOWNLOAD` is the variable puppeteer's own error message
suggests. The build does not need a browser.

Optional cleanup of the broken cache (so a later `puppeteer` run does not
hit the same error):

```bash
rm -rf /root/.cache/puppeteer/chrome/linux-150.0.7871.24 \
       /root/.cache/puppeteer/chrome-headless-shell/linux-150.0.7871.24
```

If `npm ci` still fails:

```bash
PUPPETEER_SKIP_DOWNLOAD=true npm install --no-audit --no-fund
# or, if a postinstall is genuinely needed:
npm ci --ignore-scripts && npm rebuild esbuild
```

## The permanent fix (Karim)

Drop the unused dependency — then `npm ci` never runs that script again:

```diff
--- a/package.json
+++ b/package.json
@@
-    "puppeteer": "^25.2.0",
```

If the dependency has to stay (a local screenshot script uses it), pin the
skip in the server's `.npmrc` instead — but `.npmrc` keys are passed to the
script as `npm_config_*`, and puppeteer reads `PUPPETEER_SKIP_DOWNLOAD`, so
the environment variable is the reliable one:

```bash
echo 'export PUPPETEER_SKIP_DOWNLOAD=true' >> ~/.bashrc
```

## Note

A failed `npm ci` does **not** take the site down: `npm ci` only touches
`node_modules/`, and the live site is served from `dist/`. The old build
keeps serving until `npm run build` succeeds.
