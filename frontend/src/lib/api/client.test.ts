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
});
