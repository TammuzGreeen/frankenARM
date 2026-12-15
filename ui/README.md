# UARM UI checks

From `ui/`:

```sh
npm ci
npx playwright install chromium
npm test
npm run test:browser
```

The browser check builds the production bundle and serves `/ui/` through
`uarm.web` on loopback port 18747. It uses isolated simulated state below
`state/benchmark-v4/ui-browser/`, never production state or hardware.
No existing server is reused.

At 375, 390, 768 and 1440 px, it checks that the dashboard renders before the
first overview response, after an empty response, with a job, after the job
clears and with a different job. It also checks details reset, horizontal
overflow, browser exceptions and failed requests. Job responses are browser
fixtures; other requests use the real Python server and its security headers.
This is not a physical-rip or live-camera qualification.
