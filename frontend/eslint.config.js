import js from '@eslint/js';
import svelte from 'eslint-plugin-svelte';
import globals from 'globals';
import ts from 'typescript-eslint';
import svelteConfig from './svelte.config.js';

/**
 * Mechanical guardrails for finances-v2 frontend:
 *  - Strict TypeScript & Svelte checks (zero warnings tolerated).
 *  - Shared UI primitives live in src/lib/ui/; routes cannot import headless UI libs or
 *    bypass design tokens with inline styles or raw hex colors.
 *  - Unapproved suppressions (@ts-ignore, eslint-disable) and skipped tests fail lint.
 */
export default ts.config(
	js.configs.recommended,
	...ts.configs.recommended,
	...svelte.configs.recommended,
	{
		languageOptions: {
			globals: {
				...globals.browser,
				...globals.node
			}
		}
	},
	{
		files: ['**/*.svelte', '**/*.svelte.ts', '**/*.svelte.js'],
		languageOptions: {
			parserOptions: {
				projectService: true,
				extraFileExtensions: ['.svelte'],
				parser: ts.parser,
				svelteConfig
			}
		}
	},
	{
		// Ban unapproved TypeScript suppressions and skipped tests everywhere.
		rules: {
			'svelte/no-navigation-without-resolve': 'off',
			'@typescript-eslint/ban-ts-comment': [
				'error',
				{
					'ts-ignore': true,
					'ts-nocheck': true,
					'ts-check': false,
					'ts-expect-error': 'allow-with-description',
					minimumDescriptionLength: 10
				}
			],
			'no-restricted-syntax': [
				'error',
				{
					selector:
						"CallExpression[callee.property.name=/^(skip|only)$/][callee.object.name=/^(describe|it|test)$/]",
					message:
						'Do not commit skipped or focused tests (.skip/.only). Fix the test or remove it before merging.'
				}
			]
		}
	},
	{
		// Module boundary: feature & route code must use canonical primitives from $lib/ui
		// instead of importing underlying UI libraries or raw stylesheets directly.
		files: ['src/routes/**/*.{ts,svelte}'],
		ignores: ['src/routes/+layout.svelte'],
		rules: {
			'no-restricted-imports': [
				'error',
				{
					patterns: [
						{
							group: ['bits-ui', 'bits-ui/*', '@radix-ui/*', '@headlessui/*'],
							message:
								'Do not import headless UI libraries directly in routes. Extend or wrap primitives in src/lib/ui/ and import from "$lib/ui".'
						},
						{
							group: ['@codemirror/*'],
							message:
								'Use TextEditor from "$lib/ui". It loads CodeMirror only once a text is opened.'
						},
						{
							group: ['$lib/design/*.css', '../lib/design/*.css'],
							message:
								'Design stylesheets are loaded once in src/routes/+layout.svelte. Use primitives from "$lib/ui" or semantic classes from src/lib/design/patterns.css.'
						}
					]
				}
			]
		}
	},
	{
		// Ban raw inline color literals outside design tokens & tests.
		files: ['src/**/*.{ts,svelte}'],
		ignores: ['src/lib/design/**', 'src/lib/api/schema.ts', 'src/**/*.test.ts'],
		rules: {
			'no-restricted-syntax': [
				'error',
				{
					selector: 'Literal[value=/^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$/]',
					message:
						'Raw hex color literals are forbidden outside src/lib/design/tokens.css. Reference a CSS design token variable instead.'
				},
				{
					selector:
						"CallExpression[callee.property.name=/^(skip|only)$/][callee.object.name=/^(describe|it|test)$/]",
					message:
						'Do not commit skipped or focused tests (.skip/.only). Fix the test or remove it.'
				}
			]
		}
	},
	{
		ignores: [
			'build/',
			'.svelte-kit/',
			'dist/',
			'node_modules/',
			'src/lib/api/schema.ts'
		]
	}
);
