import { screen, waitFor } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import {
	backend,
	expectFieldError,
	field,
	findAlert,
	findField,
	linksAbove,
	open,
	press,
	settle,
	type
} from './testing/harness';

const heading = () => screen.findByRole('heading', { level: 1, name: 'Choose your main currency' });

describe('the first run', () => {
	it.each([
		['/accounts', () => screen.findByText('No accounts yet', { exact: false })],
		['/accounts/new', () => screen.findByLabelText('Name')],
		['/accounts/20', () => screen.findByRole('heading', { level: 1, name: 'Everyday' })]
	])('asks for the main currency before %s, then carries on there', async (path, content) => {
		if (path === '/accounts/20') backend.addAccount({ name: 'Everyday' });

		await open(path);

		await heading();
		expect(await findField('Currency name')).toHaveValue('US Dollar');
		expect(field('Currency code')).toHaveValue('USD');
		expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
		await settle();
		expect(linksAbove()).toEqual([]);
		expect(backend.reads.filter((read) => read.includes('valuation'))).toEqual([]);

		await press('Save currency');

		expect(await content()).toBeVisible();
		expect(screen.queryByRole('heading', { name: 'Choose your main currency' })).toBeNull();
		expect(backend.assets).toEqual([expect.objectContaining({ name: 'US Dollar', symbol: 'USD' })]);
		expect(backend.mainId).toBe(backend.assets[0]!.id);
	});

	it('uses the asset that already has the code', async () => {
		backend.addAsset('Euro', 'EUR');
		const dollar = backend.addAsset('Dollar', 'USD');

		await open('/accounts');
		await type(await findField('Currency code'), 'usd');
		await press('Save currency');

		await waitFor(() => expect(backend.mainId).toBe(dollar.id));
		expect(await screen.findByText('No accounts yet', { exact: false })).toBeVisible();
		expect(backend.assets).toHaveLength(2);
	});

	it('carries on from a failure halfway without a second asset', async () => {
		backend.failNext('PUT', /base_asset_id$/, 'The database is locked');

		await open('/accounts');
		await type(await findField('Currency name'), 'Euro');
		await type(field('Currency code'), 'EUR');
		await press('Save currency');

		await findAlert('The database is locked');
		expect(field('Currency name')).toHaveValue('Euro');
		expect(field('Currency code')).toHaveValue('EUR');
		expect(backend.mainId).toBeNull();

		await press('Save currency');

		await waitFor(() => expect(backend.mainId).not.toBeNull());
		expect(backend.assets).toEqual([expect.objectContaining({ name: 'Euro', symbol: 'EUR' })]);
	});

	it('needs a code', async () => {
		await open('/accounts');
		await type(await findField('Currency code'), ' ');
		await press('Save currency');

		await expectFieldError('Currency code', 'Enter a currency code');
		expect(backend.sent).toEqual([]);
	});
});
