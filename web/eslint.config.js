// ESLint for the TwinSeek web UI. Run: npm run lint
// Besides React correctness, it enforces the browser-side security decisions from the audit
// (docs/security/predeploy-audit.md), so a later change can't quietly undo them.
import js from '@eslint/js'
import globals from 'globals'
import react from 'eslint-plugin-react'
import reactHooks from 'eslint-plugin-react-hooks'

const SECURITY_SYNTAX = [
  {
    // M1: raw HTML would bypass ReactMarkdown's sanitising and the image/link lockdown.
    selector: "JSXAttribute[name.name='dangerouslySetInnerHTML']",
    message: 'No raw HTML (audit M1). Render text or use ReactMarkdown with the locked-down options.',
  },
  {
    // M1: answers come from the model, which can be steered by a poisoned document. Images
    // would let it send conversation text to another site, so every ReactMarkdown drops them.
    selector: "JSXOpeningElement[name.name='ReactMarkdown']:not(:has(JSXAttribute[name.name='disallowedElements']))",
    message: "ReactMarkdown must set disallowedElements={['img']} (audit M1: image exfiltration).",
  },
  {
    selector: "JSXOpeningElement[name.name='ReactMarkdown']:not(:has(JSXAttribute[name.name='urlTransform']))",
    message: 'ReactMarkdown must set urlTransform so model output cannot create real links (audit M1).',
  },
  {
    selector: "JSXOpeningElement[name.name='ReactMarkdown'] > JSXAttribute[name.name=/^(rehypePlugins|skipHtml)$/]",
    message: 'Do not enable raw HTML in markdown (rehype-raw / skipHtml changes need a security review).',
  },
  {
    // The API token lives only in memory (from the page's meta tag); never persist it.
    selector: "MemberExpression[object.name=/^(localStorage|sessionStorage)$/]",
    message: 'Do not use web storage: the API token and answers must not outlive the page.',
  },
  {
    selector: "MemberExpression[object.name='document'][property.name='cookie']",
    message: 'The session cookie is HttpOnly; do not read or write cookies from scripts.',
  },
  {
    selector: "CallExpression[callee.object.name='window'][callee.property.name='open']",
    message: 'window.open from model content enables phishing (audit M1). Use in-app navigation.',
  },
  {
    selector: "AssignmentExpression > MemberExpression.left[property.name=/^(innerHTML|outerHTML)$/]",
    message: 'No innerHTML/outerHTML assignments (XSS).',
  },
]

export default [
  { ignores: ['dist/**', 'node_modules/**'] },
  js.configs.recommended,
  {
    files: ['src/**/*.{js,jsx}'],
    languageOptions: {
      ecmaVersion: 2023,
      sourceType: 'module',
      globals: globals.browser,
      parserOptions: { ecmaFeatures: { jsx: true } },
    },
    settings: { react: { version: 'detect' } },
    plugins: { react, 'react-hooks': reactHooks },
    rules: {
      ...react.configs.recommended.rules,
      ...react.configs['jsx-runtime'].rules,
      'react-hooks/rules-of-hooks': 'error',
      'react-hooks/exhaustive-deps': 'warn',
      'react/prop-types': 'off',
      'react/no-danger': 'error',
      'react/jsx-no-target-blank': ['error', { enforceDynamicLinks: 'always' }],
      'react/jsx-no-script-url': 'error',
      'no-eval': 'error',
      'no-implied-eval': 'error',
      'no-new-func': 'error',
      'no-script-url': 'error',
      'no-unused-vars': ['error', { argsIgnorePattern: '^_', varsIgnorePattern: '^_' }],
      'no-restricted-syntax': ['error', ...SECURITY_SYNTAX],
      // H1/H2: every API call must carry X-KB-Token and go through one place that handles 401s.
      'no-restricted-globals': ['error', {
        name: 'fetch', message: 'Call the API through src/api.js so the X-KB-Token header is always sent (audit H1/H2).',
      }, {
        name: 'XMLHttpRequest', message: 'Use src/api.js (audit H1/H2).',
      }],
      'no-console': ['error', { allow: ['warn', 'error'] }],
    },
  },
  {
    files: ['src/api.js'],
    rules: { 'no-restricted-globals': 'off' },
  },
  {
    files: ['*.config.js'],
    languageOptions: { globals: globals.node, sourceType: 'module' },
  },
]
