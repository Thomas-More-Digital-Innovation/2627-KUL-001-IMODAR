import { expect, test } from '@playwright/test';
import { mockAccess } from './access-mocks';
import { signIn } from './sign-in';

test.beforeEach(({ page }) => signIn(page));

test('admin manages personal, role-based, and field-level access', async ({ page }) => {
  const sent = await mockAccess(page);
  await page.goto('/admin/access');

  await page.getByRole('button', { name: /Ada Admin/ }).click();
  await expect(page.getByText('Administrators can access every study.')).toBeVisible();
  await expect(page.getByRole('checkbox', { name: /Synthetic cohort A/ })).toBeDisabled();

  await page.getByRole('button', { name: /Ian Intern/ }).click();
  await expect(page.getByRole('checkbox', { name: /Draft cohort/ })).toHaveCount(0);
  await page.getByRole('checkbox', { name: /Synthetic cohort A/ }).check();
  const studySearch = page.getByRole('searchbox', { name: 'Search studies' });
  await studySearch.fill('cohort B');
  await expect(page.getByRole('checkbox', { name: /Synthetic cohort A/ })).toHaveCount(0);
  await studySearch.fill('no such study');
  await expect(page.getByText('No studies match.')).toBeVisible();
  await studySearch.fill('');
  await expect(page.getByRole('checkbox', { name: /Synthetic cohort A/ })).toBeChecked();
  await page.getByRole('button', { name: 'Save access' }).click();
  await expect(page.getByRole('status')).toContainText('Study access saved for Ian Intern');
  expect(sent.studies).toEqual([{ study_ids: ['IMO-901'] }]);
  await expect(page.getByRole('button', { name: 'Save access' })).toBeDisabled();

  await page.getByRole('tab', { name: 'User types' }).click();
  await expect(page.getByText('Administrators always have every study.')).toBeVisible();
  const researcher = page.getByRole('region', { name: 'Researcher' });
  await researcher.getByRole('checkbox', { name: /Synthetic cohort B/ }).check();
  await researcher.getByRole('button', { name: 'Save' }).click();
  await expect(researcher.getByRole('status')).toContainText('Study access saved for Researcher');
  expect(sent.roleStudies).toEqual([{ study_ids: ['IMO-902'] }]);
  await expect(researcher.getByRole('button', { name: 'Save' })).toBeDisabled();

  await page.getByRole('tab', { name: 'Study access' }).click();
  await page.getByRole('button', { name: /Rhea Researcher/ }).click();
  const roleStudy = page.getByRole('checkbox', { name: /Synthetic cohort B/ });
  await expect(roleStudy).toBeChecked();
  await expect(roleStudy).toBeDisabled();
  await expect(page.getByText('via Researcher role')).toBeVisible();

  await page.getByRole('tab', { name: 'Data visibility' }).click();
  await page.getByRole('combobox', { name: 'Study', exact: true }).selectOption('IMO-901');
  const age = page.getByRole('row', { name: /^Age/ });
  await expect(age.getByRole('cell').last()).toHaveText('Intern, Researcher, Admin');
  await page.getByLabel('Search fields').fill('age');
  await expect(page.getByRole('row', { name: /Birth date/ })).toHaveCount(0);
  await page.getByLabel('Required level for Age').selectOption('Level 4');
  await expect(age.getByRole('cell').last()).toHaveText('Admin');
  await page.getByRole('button', { name: 'Save fields' }).click();
  await expect(
    page.getByRole('tabpanel', { name: 'Data visibility' }).getByRole('status'),
  ).toContainText('Saved 1 field.');
  expect(sent.fields).toEqual([
    {
      fields: [
        {
          key: 'column:omop.person.year_of_birth',
          level: 4,
        },
      ],
    },
  ]);
  await expect(page.getByLabel('Required level for Age')).toHaveValue('4');
});

test('admin edits a user and sees why the last admin cannot be demoted', async ({ page }) => {
  const sent = await mockAccess(page);
  await page.goto('/admin/users');
  await expect(page.getByText('Showing 3 of 3 users')).toBeVisible();
  await expect(page.getByRole('button', { name: /Invite user/ })).toHaveCount(0);
  await expect(page.getByLabel('Admin')).toBeDisabled();

  await page.getByRole('button', { name: 'Edit ada@example.com' }).click();
  const dialog = page.getByRole('dialog', { name: 'Edit user' });
  const levelSelect = dialog.getByLabel('Access level');
  await expect(levelSelect).toBeDisabled();
  await expect(levelSelect.locator('option:checked')).toHaveText('Full access');
  await dialog.getByRole('combobox', { name: /^Role/ }).selectOption('researcher');
  await expect(levelSelect).toBeEnabled();
  await dialog.getByRole('button', { name: 'Save changes' }).click();
  await expect(dialog.getByRole('alert')).toContainText('At least one active administrator');
  await dialog.getByRole('button', { name: 'Cancel' }).click();

  await page.getByRole('button', { name: 'Edit ian@example.com' }).click();
  await levelSelect.selectOption('Level 2');
  await dialog.getByRole('button', { name: 'Save changes' }).click();
  await expect(dialog).toBeHidden();
  expect(sent.user.at(-1)).toEqual({ role: 'intern', status: 'active', access_level: 2 });

  await page.getByRole('button', { name: 'Edit ian@example.com' }).click();
  await dialog.getByRole('combobox', { name: /^Role/ }).selectOption('admin');
  await expect(levelSelect).toBeDisabled();
  await expect(levelSelect.locator('option:checked')).toHaveText('Full access');
  await dialog.getByRole('button', { name: 'Save changes' }).click();
  await expect(dialog).toBeHidden();
  expect(sent.user.at(-1)).toEqual({ role: 'admin', status: 'active', access_level: null });
});

test('saving an unrelated study change preserves overlapping personal grants', async ({ page }) => {
  const sent = await mockAccess(page);
  await page.goto('/admin/access');

  await page.getByRole('button', { name: /Rhea Researcher/ }).click();
  await page.getByRole('checkbox', { name: /Synthetic cohort B/ }).check();
  await page.getByRole('button', { name: 'Save access' }).click();
  await expect(page.getByRole('status')).toContainText('Study access saved for Rhea Researcher');

  await page.getByRole('tab', { name: 'User types' }).click();
  const researcher = page.getByRole('region', { name: 'Researcher' });
  await researcher.getByRole('checkbox', { name: /Synthetic cohort B/ }).check();
  await researcher.getByRole('button', { name: 'Save' }).click();
  await expect(researcher.getByRole('status')).toContainText('Study access saved for Researcher');

  await page.getByRole('tab', { name: 'Study access' }).click();
  const overlappingStudy = page.getByRole('checkbox', { name: /Synthetic cohort B/ });
  await expect(overlappingStudy).toBeChecked();
  await expect(overlappingStudy).toBeDisabled();
  await expect(page.getByText('via Researcher role')).toBeVisible();
  await expect(page.getByText('also granted personally')).toBeVisible();

  await page.getByRole('checkbox', { name: /Synthetic cohort A/ }).check();
  await page.getByRole('button', { name: 'Save access' }).click();
  await expect(page.getByRole('status')).toContainText('Study access saved for Rhea Researcher');
  expect(sent.studies.at(-1)).toEqual({ study_ids: ['IMO-902', 'IMO-901'] });

  await page.getByRole('checkbox', { name: /Synthetic cohort A/ }).uncheck();
  await page.getByRole('button', { name: 'Save access' }).click();
  await expect(page.getByRole('status')).toContainText('Study access saved for Rhea Researcher');
  expect(sent.studies.at(-1)).toEqual({ study_ids: ['IMO-902'] });
});
