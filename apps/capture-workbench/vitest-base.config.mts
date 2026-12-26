import { defineConfig } from 'vitest/config';

// Since version 25, Node.js defines a localStorage global of its own, which is
// undefined unless Node.js gets a storage file. Vitest keeps a global that
// Node.js defines, so without this option the specs do not see jsdom's.
export default defineConfig({
  test: { execArgv: ['--no-experimental-webstorage'] },
});
