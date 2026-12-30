import { expect, test } from '@playwright/test'

test('Milestone 1: manage Invoice Ninja on Services and Service Detail', async ({ page }, info) => {
  const phone = info.project.name === 'phone'
  const failures: string[] = []
  page.on('pageerror', (error) => failures.push(`pageerror: ${error.message}`))
  page.on('response', (response) => {
    if (response.status() >= 400) {
      failures.push(`${response.status()} ${new URL(response.url()).pathname}`)
    }
  })

  await page.addInitScript(() => {
    document.cookie = '__Host-hb-csrf=m1-test-session; Path=/; Secure; SameSite=Strict'
  })

  async function captureCheck(name: string) {
    await page.evaluate(() => document.fonts.ready)
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - window.innerWidth,
    )
    expect(overflow, `${name} horizontal overflow`).toBeLessThanOrEqual(1)
    await page.evaluate(() => window.scrollTo(0, 0))
    await page.screenshot({
      path: info.outputPath(`${name}.png`),
      fullPage: true,
      animations: 'disabled',
    })
  }

  // 1. Open Services home and verify bootstrapped Invoice Ninja service + initial receipt.
  await page.goto('/')
  const main = page.getByRole('main')
  await expect(main.getByRole('heading', { name: 'Services', exact: true })).toBeVisible()
  await expect(main.getByRole('link', { name: 'Invoice Ninja', exact: true })).toBeVisible()
  await expect(main.getByText('Expected host has never reported')).toBeVisible()
  await expect(main.getByText(/TarkilNAS/)).toBeVisible()
  await expect(main.getByText('Worker readback', { exact: true })).toBeVisible()
  await captureCheck('services-home')

  // 2. Open Invoice Ninja detail — everything on one page!
  await main.getByRole('link', { name: 'Invoice Ninja', exact: true }).click()
  await expect(main.getByRole('heading', { name: 'Invoice Ninja', exact: true })).toBeVisible()
  await expect(main.getByText('Retention managed by homelab-infra')).toBeVisible()
  await expect(main.getByText('Next 3 runs (Asia/Singapore)')).toBeVisible()
  await expect(main.getByText('Invoices, clients, documents and application files.')).toBeVisible()
  const pointsTab = main.getByRole('tab', { name: /Recovery points \d+/ })
  await expect(pointsTab).toBeVisible()
  const initialCount = Number((await pointsTab.innerText()).match(/(\d+)/)![1])

  // 3. Test connection on worker and wait for verified connection status.
  await main.getByRole('button', { name: 'Test connection' }).click()
  await expect(main.getByText('Connection and storage checks passed.')).toBeVisible({
    timeout: 15_000,
  })

  // 4. Edit schedule and add a filter label inline.
  await main.getByRole('button', { name: 'Edit schedule' }).click()
  const newCron = phone ? '15 3 * * *' : '30 4 * * *'
  const cronInput = main.getByLabel(/Cron schedule/)
  await cronInput.fill(newCron)
  const newLabel = phone ? 'Mobile-Check' : 'Finance'
  await main.getByLabel('Filter labels').fill(newLabel)
  await main.getByRole('button', { name: 'Add', exact: true }).click()
  await captureCheck('service-detail-edit')
  await main.getByRole('button', { name: 'Save changes' }).click()
  await expect(cronInput).toBeHidden()
  await expect(main.getByText(newCron, { exact: true })).toBeVisible()
  // Worker sync clears Pending worker sync automatically!
  await expect(main.getByText('Pending worker sync')).toBeHidden({ timeout: 10_000 })

  // 5. Trigger a manual backup and follow it to verified readback on the same page!
  await main.getByRole('button', { name: 'Back up now' }).click()
  await expect(main.getByText('Verified by worker readback.', { exact: true })).toBeVisible({
    timeout: 25_000,
  })
  // Recovery points count increased by 1, and the earlier restore-tested copy remains visible!
  await expect(
    main.getByRole('tab', { name: new RegExp(`Recovery points ${initialCount + 1}`) }),
  ).toBeVisible({ timeout: 10_000 })
  await expect(main.getByText(/Isolated drill verified an earlier copy/)).toBeVisible()
  await captureCheck('service-detail')

  // 6. Return to Services and filter by the newly added label.
  await main.getByRole('link', { name: 'Services', exact: true }).first().click()
  await expect(main.getByRole('heading', { name: 'Services', exact: true })).toBeVisible()
  await main.getByRole('button', { name: newLabel, exact: true }).click()
  await expect(main.getByRole('link', { name: 'Invoice Ninja', exact: true })).toBeVisible()

  expect(failures).toEqual([])
})
