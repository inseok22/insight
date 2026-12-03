import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import ts from 'typescript';

const source = readFileSync(new URL('../src/utils/redirect.ts', import.meta.url), 'utf8');
const { outputText } = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext } });
const { safeRedirectUrl } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`);
const origin = 'https://insight.example';

test('missing redirect falls back to the login page', () => {
  assert.equal(safeRedirectUrl(null, origin), '/login');
  assert.equal(safeRedirectUrl('', origin), '/login');
});

test('external Desk login URLs and same-origin paths are kept', () => {
  assert.equal(
    safeRedirectUrl('https://tslurmdesk.example/dex/auth/local?client_id=desk&state=abc', origin),
    'https://tslurmdesk.example/dex/auth/local?client_id=desk&state=abc',
  );
  assert.equal(safeRedirectUrl('http://10.0.0.5:5556/dex/auth', origin), 'http://10.0.0.5:5556/dex/auth');
  assert.equal(safeRedirectUrl('/login', origin), 'https://insight.example/login');
});

test('script and non-http schemes are rejected', () => {
  for (const value of [
    'javascript:alert(1)',
    'JaVaScRiPt:alert(1)',
    ' javascript:alert(1)',
    'java\nscript:alert(1)',
    'java\tscript:alert(1)',
    'data:text/html,<script>alert(1)</script>',
    'vbscript:msgbox(1)',
    'file:///etc/passwd',
    'blob:https://insight.example/1234',
  ]) {
    assert.equal(safeRedirectUrl(value, origin), '/login', value);
  }
});

test('unparseable input falls back', () => {
  assert.equal(safeRedirectUrl('https://', origin), '/login');
  assert.equal(safeRedirectUrl('http://[::1', origin), '/login');
});
