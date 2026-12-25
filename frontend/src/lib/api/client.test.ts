import { describe, expect, it } from 'vitest';
import { unwrap } from './client';

describe('API client unwrap helper', () => {
	it('returns response data on success', async () => {
		const response = new Response('{}', { status: 200 });
		const result = await unwrap(Promise.resolve({ data: { ok: true }, response }));
		expect(result).toEqual({ ok: true });
	});

	it('throws detail message when backend returns an error payload', async () => {
		const response = new Response('{}', { status: 400 });
		await expect(
			unwrap(Promise.resolve({ error: { detail: 'Bad setting key' }, response }))
		).rejects.toThrow('Bad setting key');
	});

	it('puts every message of a validation error into words', async () => {
		const response = new Response('{}', { status: 422 });
		const error = {
			detail: [
				{ type: 'value_error', loc: ['body', 'name'], msg: 'name must not be blank' },
				{ type: 'value_error', loc: ['body', 'mask'], msg: 'mask must be at most 16 characters' }
			]
		};

		const message = await unwrap(Promise.resolve({ error, response })).then(
			() => 'no error',
			(reason: Error) => reason.message
		);

		expect(message).toContain('name must not be blank');
		expect(message).toContain('mask must be at most 16 characters');
		expect(message).not.toContain('[object Object]');
	});
});
