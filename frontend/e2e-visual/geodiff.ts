// Compares two geometry dumps (geometry.spec.ts) element by element.
//   node e2e-visual/geodiff.ts <before-dir> <after-dir> [--per-screen N]
// Reports box changes of 0.5px or more and computed-style changes. Colors are
// compared in sRGB: within COLOR_TOLERANCE (0-255, per channel) they count as
// equal, since oklch and hex round differently. What is inside an <svg> (the
// drawing of an icon) is left out; the svg element itself is compared.
// Exits 1 when anything differs.
import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'

type Row = {
  path: string
  cls: string
  text: string
  box: number[]
  [prop: string]: string | number[]
}
type Rgba = [number, number, number, number]

const COLOR_TOLERANCE = Number(process.env.COLOR_TOLERANCE ?? 3)
const BOX_TOLERANCE = 0.5
const COLOR_PROPS = new Set([
  'color',
  'background-color',
  'border-top-color',
  'border-bottom-color',
])
const SKIPPED = new Set(['path', 'cls', 'text', 'box'])
const CSS_INFINITE_RADIUS = 9999

function oklabToRgb(lightness: number, a: number, b: number): [number, number, number] {
  const l = (lightness + 0.3963377774 * a + 0.2158037573 * b) ** 3
  const m = (lightness - 0.1055613458 * a - 0.0638541728 * b) ** 3
  const s = (lightness - 0.0894841775 * a - 1.291485548 * b) ** 3
  const linear = [
    4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
    -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
    -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s,
  ]
  const gamma = (value: number) => {
    const x = Math.min(Math.max(value, 0), 1)
    return 255 * (x <= 0.0031308 ? 12.92 * x : 1.055 * x ** (1 / 2.4) - 0.055)
  }
  return [gamma(linear[0]), gamma(linear[1]), gamma(linear[2])]
}

function parseAlpha(value: string | undefined): number {
  if (!value) return 1
  return value.endsWith('%') ? Number(value.slice(0, -1)) / 100 : Number(value)
}

function parseColor(value: string): Rgba | null {
  const number = '(-?[\\d.e-]+%?)'
  const rgb = value.match(/^rgba?\(([\d.]+),\s*([\d.]+),\s*([\d.]+)(?:,\s*([\d.]+))?\)$/)
  if (rgb) return [Number(rgb[1]), Number(rgb[2]), Number(rgb[3]), parseAlpha(rgb[4])]
  const ok = value.match(
    new RegExp(`^(oklch|oklab)\\(${number}\\s+${number}\\s+${number}(?:\\s*/\\s*${number})?\\)$`),
  )
  if (!ok) return null
  const lightness = ok[2].endsWith('%') ? Number(ok[2].slice(0, -1)) / 100 : Number(ok[2])
  let a = Number(ok[3])
  let b = Number(ok[4])
  if (ok[1] === 'oklch') {
    const hue = (b * Math.PI) / 180
    ;[a, b] = [a * Math.cos(hue), a * Math.sin(hue)]
  }
  return [...oklabToRgb(lightness, a, b), parseAlpha(ok[5])]
}

function colorDelta(before: string, after: string): number {
  const a = parseColor(before)
  const b = parseColor(after)
  if (!a || !b) return before === after ? 0 : Infinity
  if (a[3] === 0 && b[3] === 0) return 0
  return Math.max(...[0, 1, 2].map((i) => Math.abs(a[i] - b[i])), Math.abs(a[3] - b[3]) * 255)
}

/** Visible shadow layers only, with colors as rounded sRGB. */
function shadowLayers(value: string): string[] {
  if (value === 'none') return []
  return value
    .split(/,\s*(?![^()]*\))/)
    .map((layer) => {
      const match = layer.trim().match(/^((?:rgba?|oklab|oklch)\([^)]*\))\s*(.*)$/)
      if (!match) return layer.trim()
      const color = parseColor(match[1])
      if (!color || color[3] === 0 || match[2] === '0px 0px 0px 0px') return ''
      return `${color.slice(0, 3).map(Math.round).join(',')}/${color[3].toFixed(2)} ${match[2]}`
    })
    .filter(Boolean)
}

function sameRadius(before: string, after: string): boolean {
  return parseFloat(before) >= CSS_INFINITE_RADIUS && parseFloat(after) >= CSS_INFINITE_RADIUS
}

function compareRow(before: Row, after: Row): string[] {
  const diffs: string[] = []
  if (before.box.some((value, index) => Math.abs(value - after.box[index]) >= BOX_TOLERANCE)) {
    diffs.push(`box ${JSON.stringify(before.box)} -> ${JSON.stringify(after.box)}`)
  }
  for (const [prop, value] of Object.entries(before)) {
    if (SKIPPED.has(prop) || typeof value !== 'string') continue
    const next = String(after[prop])
    if (next === value) continue
    if (COLOR_PROPS.has(prop) && colorDelta(value, next) <= COLOR_TOLERANCE) continue
    if (prop === 'box-shadow' && shadowLayers(value).join() === shadowLayers(next).join()) continue
    if (prop === 'border-radius' && sameRadius(value, next)) continue
    diffs.push(`${prop}: ${value} -> ${next}`)
  }
  return diffs
}

function load(dir: string, file: string): Map<string, Row> {
  const rows = JSON.parse(readFileSync(join(dir, file), 'utf8')) as Row[]
  const outsideIcons = rows.filter((row) => !/\/svg\[\d+\]\//.test(row.path))
  return new Map(outsideIcons.map((row) => [row.path, row]))
}

const [beforeDir, afterDir] = process.argv.slice(2)
if (!beforeDir || !afterDir) {
  console.error('usage: node e2e-visual/geodiff.ts <before-dir> <after-dir> [--per-screen N]')
  process.exit(2)
}
const perScreenFlag = process.argv.indexOf('--per-screen')
const perScreen = perScreenFlag > 0 ? Number(process.argv[perScreenFlag + 1]) : 10

let total = 0
for (const file of readdirSync(beforeDir)
  .filter((name) => name.endsWith('.json'))
  .sort()) {
  const before = load(beforeDir, file)
  const after = load(afterDir, file)
  const issues: string[] = []
  const onlyOneSide =
    [...before.keys()].filter((path) => !after.has(path)).length +
    [...after.keys()].filter((path) => !before.has(path)).length
  if (onlyOneSide) issues.push(`  DOM differs: ${onlyOneSide} elements on one side only`)
  for (const [path, row] of before) {
    const other = after.get(path)
    if (!other) continue
    const diffs = compareRow(row, other)
    if (diffs.length) {
      const name = path.split('/').at(-1)
      issues.push(
        `  ${name} .${other.cls.slice(0, 90)} '${other.text}'\n      ${diffs.join('\n      ')}`,
      )
    }
  }
  total += issues.length
  console.log(`== ${file.replace(/\.json$/, '')}: ${issues.length} elements differ`)
  issues.slice(0, perScreen).forEach((issue) => console.log(issue))
}
process.exit(total ? 1 : 0)
