import { test, expect } from '@playwright/test'

const BASE_URL = process.env.BASE_URL ?? 'http://localhost:4173'
if (process.env.PLAYWRIGHT_CHROMIUM_PATH) {
  test.use({ launchOptions: { executablePath: process.env.PLAYWRIGHT_CHROMIUM_PATH } })
}

test.describe('Theme Toggle', () => {
  test('toggling .dark class changes body background color', async ({ page }) => {
    await page.goto(`${BASE_URL}/`)
    await page.waitForLoadState('networkidle')

    const lightBg = await page.evaluate(() => {
      localStorage.removeItem('theme')
      document.documentElement.classList.remove('dark')
      return window.getComputedStyle(document.body).backgroundColor
    })

    const darkBg = await page.evaluate(() => {
      document.documentElement.classList.add('dark')
      return window.getComputedStyle(document.body).backgroundColor
    })

    expect(lightBg).toBe('rgb(251, 251, 250)')
    expect(darkBg).toBe('rgb(17, 19, 21)')
  })

  test('theme toggle button switches between light and dark mode', async ({ page }) => {
    await page.addInitScript(() => {
      localStorage.setItem('theme', 'light')
    })
    await page.setViewportSize({ width: 1366, height: 900 })
    await page.goto(`${BASE_URL}/`)
    await page.waitForLoadState('networkidle')

    const lightBg = await page.evaluate(() => window.getComputedStyle(document.body).backgroundColor)
    expect(lightBg).toBe('rgb(251, 251, 250)')

    const toggle = page.locator('button[aria-label^="Theme:"]').first()
    await expect(toggle).toBeVisible()
    await toggle.click()

    const afterToggle = await page.evaluate(() => ({
      bg: window.getComputedStyle(document.body).backgroundColor,
      hasDarkClass: document.documentElement.classList.contains('dark'),
    }))

    expect(afterToggle.hasDarkClass).toBe(true)
    expect(afterToggle.bg).toBe('rgb(17, 19, 21)')
  })
})
