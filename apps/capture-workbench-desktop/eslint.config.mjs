import baseConfig from '../../eslint.config.mjs';

export default [
  ...baseConfig,
  {
    // `**/` matches when ESLint's base path is this project and when the
    // pre-commit hook runs ESLint from the repository root.
    ignores: ['**/src-tauri/target/**', '**/scripts/fixtures/**/target/**'],
  },
];
