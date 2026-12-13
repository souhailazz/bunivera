const test = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { resolveCustomerApiBase } = require('./customer_api_security.js');

test('allows same-origin HTTPS customer workspace and API', () => {
  assert.equal(
    resolveCustomerApiBase('https://bunivera.example/', 'https://bunivera.example/knowledge.html'),
    'https://bunivera.example',
  );
});

test('allows local development ports on loopback hosts', () => {
  assert.equal(
    resolveCustomerApiBase('http://127.0.0.1:8001', 'http://127.0.0.1:38502/knowledge.html'),
    'http://127.0.0.1:8001',
  );
});

test('rejects a different host before the customer key can be sent', () => {
  assert.throws(
    () => resolveCustomerApiBase('https://attacker.example', 'https://bunivera.example/knowledge.html'),
    /same-site/,
  );
  assert.throws(
    () => resolveCustomerApiBase('http://127.0.0.1:8001', 'http://localhost:38502/knowledge.html'),
    /same-site/,
  );
});

test('rejects remote HTTP and URL credentials or paths', () => {
  assert.throws(() => resolveCustomerApiBase('http://bunivera.example', 'https://bunivera.example/'), /must use HTTPS/);
  assert.throws(() => resolveCustomerApiBase('https://user:pass@bunivera.example', 'https://bunivera.example/'), /credentials, paths/);
  assert.throws(() => resolveCustomerApiBase('https://bunivera.example/api', 'https://bunivera.example/'), /credentials, paths/);
});

test('workspace uses browser sessions without persisting raw access keys', () => {
  const source = readFileSync(join(__dirname, 'knowledge.js'), 'utf8');
  assert.match(source, /credentials:'include'/);
  assert.match(source, /sessionStorage\.removeItem\('buniveraCustomerKey'\)/);
  assert.doesNotMatch(source, /sessionStorage\.setItem\(['"]buniveraCustomerKey['"]/);
  assert.match(source, /X-CSRF-Token/);
});
