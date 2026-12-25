<script lang="ts">
	import { onDestroy, onMount } from 'svelte';
	import { goto } from '$app/navigation';
	import { api, reasonFor, unwrap } from '$lib/api/client';
	import { Button, focusFirstInvalid, LinkButton, Notice, PageHeader } from '$lib/ui';
	import { AccountDraft } from '../account-draft.svelte';
	import AccountFields from '../AccountFields.svelte';
	import CurrencySetup from '../CurrencySetup.svelte';
	import { loadAccounts, loadAssets, loadPrices } from '../data';
	import { HoldingDraft } from '../holding-draft.svelte';
	import HoldingFields from '../HoldingFields.svelte';
	import LoadProblem from '../LoadProblem.svelte';
	import SavingNote from '../SavingNote.svelte';

	const account = new AccountDraft();
	let holding = $state<HoldingDraft | null>(null);
	let banks = $state<string[]>([]);
	let needsCurrency = $state(false);
	let loadError = $state<string | null>(null);
	let error = $state<string | null>(null);
	let form: HTMLFormElement | undefined = $state();
	let saving = $state(false);
	let isGone = false;
	let createdId: number | null = null;

	async function load() {
		loadError = null;
		try {
			const { assets, currency } = await loadAssets();
			needsCurrency = currency === null;
			if (currency === null) {
				return;
			}
			const [accounts, prices] = await Promise.all([loadAccounts(), loadPrices()]);
			banks = [...new Set(accounts.flatMap((a) => a.institution_name ?? []))].sort((a, b) =>
				a.localeCompare(b)
			);
			holding = new HoldingDraft(currency, assets, prices);
		} catch (err) {
			loadError = reasonFor(err);
		}
	}

	async function save(event: SubmitEvent) {
		event.preventDefault();
		if (saving || holding === null) {
			return;
		}
		const accountIsValid = account.validate();
		if (!holding.validate() || !accountIsValid) {
			void focusFirstInvalid(form);
			return;
		}
		saving = true;
		error = null;
		try {
			if (createdId === null) {
				const values = account.values();
				const initial = await holding.save();
				const created = await unwrap(
					api.POST('/api/accounts', {
						body: { ...values, initial_holdings: [initial], reason: 'Create manual account' }
					})
				);
				createdId = created.id;
			}
			// Still saving until the next page opens, so another click cannot add it again.
			if (!isGone) {
				await goto(`/accounts/${createdId}`);
			}
		} catch (err) {
			error = holding.explain(err, 'account');
			saving = false;
		}
	}

	onDestroy(() => {
		isGone = true;
	});

	onMount(() => {
		void load();
	});
</script>

{#if needsCurrency && !loadError}
	<CurrencySetup onsaved={load} />
{:else}
	<PageHeader title="Add account" back={{ label: 'All accounts', href: '/accounts' }} />
	{#if loadError}
		<LoadProblem reason={loadError} onretry={load} />
	{:else if holding}
		<form class="ui-form" novalidate onsubmit={save} bind:this={form}>
			<AccountFields draft={account} {banks} />
			<HoldingFields draft={holding} hint="You can add more holdings after saving." />
			{#if error}
				<Notice tone="error">{error}</Notice>
			{/if}
			<div class="ui-form__actions">
				<Button type="submit" variant="primary">Add account</Button>
				<LinkButton href="/accounts" disabled={saving}>Cancel</LinkButton>
				<SavingNote {saving} />
			</div>
		</form>
	{:else}
		<p class="ui-loading">Loading…</p>
	{/if}
{/if}
