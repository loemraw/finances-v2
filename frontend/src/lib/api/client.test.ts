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

	const UNREACHABLE = "Couldn't reach the app. Check that it's running, then try again.";

	/** The message for an answer, given what the client makes of its body. */
	function messageFor(status: number, error: unknown): Promise<string> {
		const response = new Response(typeof error === 'string' ? error : JSON.stringify(error), {
			status
		});
		return unwrap(Promise.resolve({ error, response })).then(
			() => 'no error',
			(reason: Error) => reason.message
		);
	}

	it.each([
		[502, '<html><body>Bad Gateway</body></html>'],
		[503, 'Service Unavailable'],
		[504, {}],
		[502, ''],
		[500, ''],
		[500, undefined]
	])('says the app is unreachable for a %i answered with %j', async (status, error) => {
		expect(await messageFor(status, error)).toBe(UNREACHABLE);
	});

	it("keeps the backend's own reason for a 503", async () => {
		const error = { detail: 'Plaid is not configured' };
		expect(await messageFor(503, error)).toContain('Plaid is not configured');
		expect(await messageFor(503, error)).not.toContain('reach the app');
	});

	it('does not blame the connection when the app itself failed', async () => {
		expect(await messageFor(500, 'Internal Server Error')).not.toContain('reach the app');
	});
});
