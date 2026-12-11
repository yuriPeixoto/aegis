import { mkdirSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { test } from '@playwright/test'
import { openScreen } from './open'
import { VIEWPORT, screens } from './shared'

// Writes the box and the main computed styles of every element of each screen
// to GEOMETRY_OUT (one JSON per screen), for geodiff.ts to compare two builds.

const OUT = process.env.GEOMETRY_OUT ?? join('e2e-visual', '__geometry__', 'current')
const PROPS = [
  'display',
  'font-size',
  'line-height',
  'font-weight',
  'letter-spacing',
  'padding-top',
  'padding-right',
  'padding-bottom',
  'padding-left',
  'margin-top',
  'margin-right',
  'margin-bottom',
  'margin-left',
  'border-top-width',
  'border-right-width',
  'border-bottom-width',
  'border-left-width',
  'border-radius',
  'box-shadow',
  'cursor',
  'opacity',
  'color',
  'background-color',
  'border-top-color',
  'border-bottom-color',
  'gap',
]

test.use({ viewport: VIEWPORT })

for (const screen of screens) {
  test(screen.name, async ({ page }) => {
    await openScreen(page, screen)
    // Pulsing badges would be caught at a random opacity.
    await page.addStyleTag({
      content:
        '*, *::before, *::after { animation: none !important; transition: none !important; }',
    })
    const elements = await page.evaluate((props) => {
      const rows: Record<string, unknown>[] = []
      const walk = (element: Element, path: string) => {
        const rect = element.getBoundingClientRect()
        const style = getComputedStyle(element)
        const first = element.childNodes[0]
        const row: Record<string, unknown> = {
          path,
          cls: element.getAttribute('class') ?? '',
          text:
            first?.nodeType === Node.TEXT_NODE ? (first.textContent ?? '').trim().slice(0, 30) : '',
          box: [rect.x, rect.y, rect.width, rect.height].map(
            (value) => Math.round(value * 10) / 10,
          ),
        }
        for (const prop of props) row[prop] = style.getPropertyValue(prop)
        rows.push(row)
        Array.from(element.children).forEach((child, index) =>
          walk(child, `${path}/${child.tagName.toLowerCase()}[${index}]`),
        )
      }
      walk(document.body, 'body')
      return rows
    }, PROPS)
    mkdirSync(OUT, { recursive: true })
    writeFileSync(join(OUT, `${screen.name}.json`), JSON.stringify(elements))
  })
}
