import { expect, test, type Page } from '@playwright/test';
import { mockAccess } from './access-mocks';
import { signIn } from './sign-in';

test.beforeEach(({ page }) => signIn(page));

test('user menu leads to settings', async ({ page }) => {
  await page.goto('/');
  await page.getByRole('button', { name: /Ada/ }).click();
  await page.getByRole('link', { name: 'Settings' }).click();
  await expect(page.getByRole('heading', { name: 'Profile information' })).toBeVisible();
  await page.getByRole('link', { name: 'Security' }).click();
  await expect(page.getByRole('heading', { name: 'Active sessions' })).toBeVisible();
});

test('admin filters users and opens the edit dialog', async ({ page }) => {
  await mockAccess(page);
  await page.goto('/admin/users');
  await page.getByLabel('Filter by role').selectOption('intern');
  await expect(page.getByText('Showing 1 of 3 users')).toBeVisible();
  await page.getByRole('button', { name: 'Edit ian@example.com' }).click();
  const dialog = page.getByRole('dialog', { name: 'Edit user' });
  await expect(dialog.getByRole('combobox', { name: /^Role/ })).toHaveValue('intern');
  await page.keyboard.press('Escape');
  await expect(dialog).toBeHidden();
});

test('admin reaches studies and resource access', async ({ page }) => {
  await mockAccess(page);
  await page.goto('/admin/users');
  await page.getByRole('link', { name: 'Studies' }).click();
  await expect(page.getByRole('heading', { name: 'Studies' })).toBeVisible();
  await page.getByRole('link', { name: 'Resource access' }).click();
  await expect(page.getByRole('heading', { name: 'Users & Resources access' })).toBeVisible();
});

test('researchers cannot open the dashboard', async ({ page }) => {
  await signIn(page, 'researcher');
  await page.goto('/admin/users');
  await expect(page).toHaveURL('/');
  await page.getByRole('button', { name: /Ada/ }).click();
  await expect(page.getByRole('link', { name: 'Settings' })).toBeVisible();
  await expect(page.getByRole('link', { name: 'Dashboard' })).toBeHidden();
});

function mockSessions(page: Page) {
  const sessions = [
    { id: 1, user_agent: 'Mozilla/5.0 (Windows NT 10.0) Chrome/131.0', current: true },
    { id: 2, user_agent: 'Mozilla/5.0 (iPhone; like Mac OS X) Safari/604.1', current: false },
  ].map((session) => ({
    ...session,
    created_at: '2026-01-01T09:00:00Z',
    expires_at: '2026-01-31T09:00:00Z',
  }));
  return page.route('**/api/auth/sessions', (route) => route.fulfill({ json: { sessions } }));
}

test('password confirmation must match before anything is sent', async ({ page }) => {
  await mockSessions(page);
  let sent = false;
  await page.route('**/api/auth/password', (route) => {
    sent = true;
    return route.fulfill({ status: 204 });
  });
  await page.goto('/settings/security');
  await page.getByLabel('Current password').fill('synthetic-current');
  await page.getByLabel('New password').fill('synthetic-new-password');
  await page.getByLabel('Confirm password').fill('something-else');
  await page.getByRole('button', { name: 'Update password' }).click();
  await expect(page.getByRole('alert')).toContainText('do not match');
  expect(sent).toBe(false);
  await page.getByLabel('Confirm password').fill('synthetic-new-password');
  await page.getByRole('button', { name: 'Update password' }).click();
  expect(sent).toBe(false);
  await page.getByRole('dialog').getByRole('button', { name: 'Change password' }).click();
  await expect(page.getByRole('status')).toContainText('Password updated');
});

test('signs out another device after confirmation', async ({ page }) => {
  await mockSessions(page);
  let revoked = '';
  await page.route('**/api/auth/sessions/*/revoke', (route) => {
    revoked = new URL(route.request().url()).pathname;
    return route.fulfill({ status: 204 });
  });
  await page.goto('/settings/security');
  await expect(page.getByText('Chrome on Windows')).toContainText('This device');
  await page.getByRole('button', { name: 'Sign out Safari on iOS' }).click();
  expect(revoked).toBe('');
  await page.getByRole('dialog').getByRole('button', { name: 'Sign out' }).click();
  await expect(page.getByRole('status')).toContainText('device was signed out');
  expect(revoked).toBe('/api/auth/sessions/2/revoke');
});
