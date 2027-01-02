import { expect, test } from 'bun:test';
import { localOrigin, readHost } from '../../shared/host';

test('missing, blank and localhost settings stay on IPv4 loopback', () => {
  for (const value of [undefined, '', '  ', 'localhost', ' LOCALHOST ']) {
    expect(readHost(value)).toBe('127.0.0.1');
  }
});

test('a selected interface is used for the API and the development proxy', () => {
  expect(readHost(' 192.0.2.10 ')).toBe('192.0.2.10');
  expect(localOrigin(readHost('192.0.2.10'), 4000)).toBe('http://192.0.2.10:4000');
  expect(localOrigin(readHost('::1'), 39781)).toBe('http://[::1]:39781');
  expect(localOrigin(readHost('2001:db8::5'), 4000)).toBe('http://[2001:db8::5]:4000');
});

test('wildcard listeners use loopback for local clients', () => {
  expect(readHost('0.0.0.0')).toBe('0.0.0.0');
  expect(readHost('::')).toBe('::');
  expect(localOrigin(readHost('0.0.0.0'), 39781)).toBe('http://127.0.0.1:39781');
  expect(localOrigin(readHost('0:0:0:0:0:0:0:0'), 4000)).toBe('http://[::1]:4000');
});

test('invalid HOST values fail instead of opening a wildcard listener', () => {
  for (const host of ['*', '0', '127.1', '300.1.1.1', 'http://localhost', '127.0.0.1:80', '[::1]', '::1%eth0', '/tmp/app.sock']) {
    expect(() => readHost(host)).toThrow('HOST');
  }
});
