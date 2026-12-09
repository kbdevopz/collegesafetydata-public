/* ESLint for the frontend (npm run lint; CI runs it). Kept minimal: the
   recommended JavaScript, TypeScript and React hooks rules. Only .ts and
   .tsx files are linted. */
import js from '@eslint/js'
import { defineConfig, globalIgnores } from 'eslint/config'
import reactHooks from 'eslint-plugin-react-hooks'
import globals from 'globals'
import tseslint from 'typescript-eslint'

export default defineConfig([
  globalIgnores([
    '**/dist/',
    '**/.prerender/',
    '**/node_modules/',
    '**/public/',
    '**/test-results/',
    '**/playwright-report/',
    '**/.*',
    '**/*.{js,cjs,mjs}',
  ]),
  {
    files: ['**/*.{ts,tsx}'],
    extends: [js.configs.recommended, tseslint.configs.recommended],
    plugins: { 'react-hooks': reactHooks },
    languageOptions: {
      ecmaVersion: 'latest',
      sourceType: 'module',
      globals: { ...globals.browser, ...globals.node },
    },
    rules: {
      // Added to the recommended set in ESLint 10; the old setup did not have it.
      'no-useless-assignment': 'off',
      'react-hooks/rules-of-hooks': 'error',
      'react-hooks/exhaustive-deps': 'warn',
    },
  },
])
