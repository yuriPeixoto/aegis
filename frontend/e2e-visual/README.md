# Visual comparison

Checks that a change meant to keep the screens as they are (a styling or build
upgrade) really does. It runs on the production build (`vite preview` on port
4174) with the API mocked (`shared.ts`), a fixed clock, a 1440×900 window and
web fonts blocked, so two runs of the same build match.

Two checks, both against the build before the change:

- **Screenshots** (`screens.spec.ts`): every screen in `shared.ts`, plus two focus
  states, compared with `toHaveScreenshot` to `__screens__/`.
- **Geometry** (`geometry.spec.ts` + `geodiff.ts`): the box and about 25 computed
  styles of every element, written as JSON, then diffed element by element.
  This catches 1px shifts that the screenshot threshold lets through.

Baselines depend on the machine's fonts, so they are not in git and not in CI.

## Use

Run in PowerShell, from `frontend/`. Call Playwright with `npx`: PowerShell
drops the `--` of `npm run test:visual -- …`, and the flags after it would go
to npm instead.

```powershell
# 1. On the code before the change: baselines
npm run build
npx playwright test -c playwright.visual.config.ts screens --update-snapshots
$env:GEOMETRY_OUT = 'e2e-visual/__geometry__/before'
npx playwright test -c playwright.visual.config.ts geometry

# 2. On the code after the change: compare
npm run build
npx playwright test -c playwright.visual.config.ts screens
$env:GEOMETRY_OUT = 'e2e-visual/__geometry__/after'
npx playwright test -c playwright.visual.config.ts geometry
node e2e-visual/geodiff.ts e2e-visual/__geometry__/before e2e-visual/__geometry__/after
```

`npm run test:visual` alone runs both, against the baselines already there.

A failed screenshot leaves the expected, actual and diff images in
`test-results/`. `COLOR_TOLERANCE` (default 3, out of 255 per channel) sets how
far apart two colors can be and still count as equal in `geodiff.ts`.
