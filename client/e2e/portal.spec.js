import { expect, test } from '@playwright/test'

test('admin can switch to candidate join', async ({ page }) => {
  await page.goto('/')

  await expect(page.getByRole('heading', { name: 'AI Interview Portal' })).toBeVisible()
  await page.getByRole('button', { name: 'Candidate? Join an interview' }).click()

  await expect(page.getByText('Candidate portal')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Join interview' })).toBeVisible()
})
