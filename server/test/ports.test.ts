import { expect, test } from 'bun:test';
import { devPorts, readPort } from '../../shared/ports';

test('the API and Vite share defaults and honour independent overrides', () => {
  expect(devPorts({})).toEqual({ api: 39781, web: 39780 });
  expect(devPorts({ PORT: '3001' })).toEqual({ api: 3001, web: 39780 });
  expect(devPorts({ PORT: '1', DEV_WEB_PORT: '65535' })).toEqual({ api: 1, web: 65535 });
});

test('reject invalid ports and conflicting development ports', () => {
  for (const invalid of ['', '0', '-1', '65536', '123.4', '3e3', '8080x', '0x50']) {
    expect(() => readPort('PORT', invalid)).toThrow('PORT');
    expect(() => readPort('DEV_WEB_PORT', invalid)).toThrow('DEV_WEB_PORT');
  }
  expect(() => devPorts({ PORT: '39780' })).toThrow('different ports');
});
