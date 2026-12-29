import { expect, test } from '@playwright/test'

test('manage backups in the isolated billing catalog', async ({ page }, info) => {
  const phone = info.project.name === 'phone'
  const failures: string[] = []
  page.on('pageerror', error => failures.push(error.name))
  page.on('response', response => {
    if (response.status() >= 400) failures.push(response.status() + ' ' + new URL(response.url()).pathname)
  })
  page.on('request', request => {
    if (request.url().includes('/retention/run')) failures.push('Unexpected cleanup')
  })
  await page.route('**/api/v1/**', route => route.continue({ headers: {
    ...route.request().headers(),
    'x-hb-proxy-token': 'test-channel', 'x-hb-user': 'test-user', 'x-hb-role': 'operator',
    'x-hb-expires': String(Math.floor(Date.now() / 1000) + 300),
    'x-hb-session-csrf': 'test-session', 'x-hb-csrf': 'test-session',
  } }))
  const button = (name: string) => page.getByRole('button', { name, exact: true })
  async function open(name: string) {
    if (phone) await button('Toggle navigation').click()
    await page.getByRole('navigation').getByRole('link', { name, exact: true }).click()
    await expect(page.getByRole('heading', { name, exact: true })).toBeVisible()
  }
  async function fits(name: string) {
    await page.evaluate(() => document.fonts.ready)
    await page.evaluate(() => Promise.all(document.getAnimations().filter(a => a.effect?.getTiming().iterations === 1).map(a => a.finished.catch(() => {}))))
    expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth), name).toBeLessThanOrEqual(1)
    await page.evaluate(() => window.scrollTo(0, 0))
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(resolve)))
    await page.screenshot({ path: info.outputPath(name + '.png'), fullPage: true, animations: 'disabled' })
  }
  await page.goto('/')
  await expect(page.getByText('Worker readback')).toBeVisible()
  await expect(page.locator('tbody tr').first()).toContainText('Invoice Ninja')
  await fits('protection')
  await page.getByRole('link', { name: 'Invoice pilot', exact: true }).first().click()
  const cron = page.getByLabel('Cron', { exact: true })
  const expression = phone ? '15 2 1 1 *' : '30 3 1 1 *'
  await cron.fill(expression)
  await expect(page.getByText('Billing worker · UTC', { exact: true }).first()).toBeVisible()
  await expect(page.getByText('Expiry is disabled for the billing pilot.')).toBeVisible()
  await expect(page.getByText('Override for this job')).toHaveCount(0)
  await fits('schedule')
  await button('Save').click()
  await expect(cron).toBeHidden()
  await expect(page.getByText(expression, { exact: true })).toBeVisible()
  await button('Run now').click()
  const queued = page.getByRole('link', { name: /Run #\d+ · (queued|running|success)/ })
  await expect(queued).toBeVisible()
  const id = (await queued.innerText()).match(/#(\d+)/)![1]
  await queued.click()
  await expect(page).toHaveURL(/\/runs$/)
  const details = page.getByRole('dialog', { name: new RegExp('Run #' + id + ' ') })
  await expect(details).toContainText('success', { timeout: 8500 })
  await button('Close').click()
  await fits('history')
  await button('View').first().click()
  await expect(page.getByRole('dialog')).toContainText('success')
  await button('Close').click()

  await open('Groups')
  await button('Add Group').click()
  const group = 'Office ' + info.project.name
  await page.getByLabel('Name', { exact: true }).fill(group)
  await button('Create Group').click()
  const row = page.getByRole('row').filter({ hasText: group })
  await row.getByRole('button', { name: 'Edit' }).click()
  const member = phone ? 'Work repositories' : 'Audio library'
  const option = page.getByRole('option', { name: member })
  await option.press('Space')
  await expect(option).toHaveAttribute('aria-selected', 'true')
  await page.getByRole('button', { name: /Add selected/ }).click()
  await fits('group')
  await button('Save').click()
  await expect(button('Save')).toBeHidden()
  await page.reload()
  await row.getByRole('button', { name: 'Edit' }).click()
  await expect(page.getByRole('listbox', { name: 'Members' })).toContainText(member)

  await open('Tags')
  await button('Add Tag').click()
  const tag = 'Monthly ' + info.project.name
  await page.getByLabel('Name', { exact: true }).fill(tag)
  await button('Create Tag').click()
  await expect(page.getByRole('row').filter({ hasText: tag })).toBeVisible()
  await fits('tags')

  await open('Options')
  await button('Preview Cleanup').click()
  await expect(page.getByText('Cleanup Preview')).toBeVisible()
  await expect(button('Run Cleanup')).toBeDisabled()
  await fits('preview')
  expect(failures).toEqual([])
})
