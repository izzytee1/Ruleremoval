'use strict';
const fs = require('fs');
const engine = require('./v44_engine.cjs');
let input = '';
process.stdin.setEncoding('utf8');
process.stdin.on('data', chunk => input += chunk);
process.stdin.on('end', () => {
  try {
    const payload = input.trim() ? JSON.parse(input) : {};
    const result = engine.scanExtractedDocuments(payload.documents || [], payload.learning_rules || []);
    process.stdout.write(JSON.stringify({engine: engine.scannerIdentity(), ...result}));
  } catch (error) {
    process.stderr.write(String(error && error.stack || error));
    process.exitCode = 1;
  }
});
