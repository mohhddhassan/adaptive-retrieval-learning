import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, expect, test, vi } from 'vitest';
import App from '../src/App';
import { api } from '../src/api';
import { newUser } from './setup';

// jsdom has the dialog element but does not implement its modal methods.
HTMLDialogElement.prototype.showModal ??= function () { this.open = true; };
HTMLDialogElement.prototype.close ??= function () { this.open = false; };

beforeEach(() => newUser());

async function open(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole('button', { name: 'Settings' }));
  const panel = within(await screen.findByRole('dialog', { name: 'Learning preferences' }));
  const limit = await panel.findByRole('spinbutton', { name: 'Daily limit' });
  return {
    panel, limit,
    toggle: panel.getByRole('switch', { name: 'Limit new concepts per day' }),
    save: panel.getByRole('button', { name: 'Save changes' }),
  };
}

test('a saved limit updates the automatic queue, persists when disabled and restores the default', async () => {
  const user = userEvent.setup();
  render(<App />);
  const start = () => screen.getByRole('button', { name: "Start today's session" });
  expect(await screen.findByText('3 remaining')).toBeInTheDocument();
  const form = await open(user);
  expect(form.toggle).toBeChecked();
  expect(form.limit).toHaveValue(3);
  expect(form.save).toBeDisabled();
  await user.clear(form.limit);
  await user.type(form.limit, '0');
  await user.click(form.save);
  expect(await screen.findByText('Limit reached')).toBeInTheDocument();
  expect(start()).toBeDisabled();
  expect(screen.getByRole('button', { name: 'Start' })).toBeEnabled();

  const paused = await open(user);
  await user.click(paused.toggle);
  expect(paused.limit).toBeDisabled();
  await user.click(paused.save);
  expect(await within(screen.getByRole('main')).findByText('Unlimited')).toBeInTheDocument();
  expect(start()).toBeEnabled();
  const unlimited = await open(user);
  expect(unlimited.toggle).not.toBeChecked();
  expect(unlimited.limit).toHaveValue(0);
  await user.click(unlimited.panel.getByRole('button', { name: 'Restore defaults' }));
  expect(unlimited.limit).toHaveValue(3);
  expect(unlimited.toggle).toBeChecked();
  await user.click(unlimited.save);
  expect(await screen.findByText('3 remaining')).toBeInTheDocument();
});

test('invalid values block saving and cancelling discards edits', async () => {
  const user = userEvent.setup();
  render(<App />);
  const { limit, save, panel } = await open(user);
  await user.clear(limit);
  expect(save).toBeDisabled();
  await user.type(limit, '2.5');
  expect(save).toBeDisabled();
  await user.clear(limit);
  await user.type(limit, '6');
  expect(save).toBeEnabled();
  await user.click(panel.getByRole('button', { name: 'Cancel' }));
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  expect((await api.preferences()).dailyNewCap).toBe(3);
});

test('a failed save keeps the form open for retry', async () => {
  const user = userEvent.setup();
  render(<App />);
  const { limit, save } = await open(user);
  await user.clear(limit);
  await user.type(limit, '5');
  const put = vi.spyOn(api, 'savePreferences').mockRejectedValueOnce(new Error('Could not save'));
  try {
    await user.click(save);
    expect(await screen.findByRole('alert')).toHaveTextContent('Could not save');
    expect(limit).toHaveValue(5);
    await user.click(save);
    expect(await screen.findByText('5 remaining')).toBeInTheDocument();
  } finally {
    put.mockRestore();
  }
});

test('a load error cannot overwrite the current preference with a blank form', async () => {
  const user = userEvent.setup();
  await api.savePreferences({ dailyLimitEnabled: false, dailyNewCap: 6 });
  const get = vi.spyOn(api, 'preferences').mockRejectedValueOnce(new Error('Unable to load preferences'));
  try {
    render(<App />);
    await user.click(await screen.findByRole('button', { name: 'Settings' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Unable to load preferences');
    expect(screen.getByRole('button', { name: 'Save changes' })).toBeDisabled();
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    const form = await open(user);
    expect(form.toggle).not.toBeChecked();
    expect(form.limit).toHaveValue(6);
  } finally {
    get.mockRestore();
  }
});
