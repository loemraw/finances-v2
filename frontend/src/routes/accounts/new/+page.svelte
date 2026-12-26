<script lang="ts">
	import { onDestroy } from 'svelte';
	import { page } from '$app/state';
	import { api, reasonFor, unwrap } from '$lib/api/client';
	import { goOn, reload } from '$lib/moves';
	import { upFrom } from '$lib/navigation';
	import { Button, focusFirstInvalid, LinkButton, Notice, PageHeader } from '$lib/ui';
	import { AccountDraft } from '../account-draft.svelte';
	import AccountFields from '../AccountFields.svelte';
	import CurrencySetup from '../CurrencySetup.svelte';
	import LoadProblem from '../LoadProblem.svelte';
	import SavingNote from '../SavingNote.svelte';
	import type { PageProps } from './$types';

	let { data }: PageProps = $props();

	const draft = $derived(data.state === 'ready' ? new AccountDraft(data.banks) : null);
	let error = $state<string | null>(null);
	let form: HTMLFormElement | undefined = $state();
	let saving = $state(false);
	let isGone = false;

	async function save(event: SubmitEvent) {
		event.preventDefault();
		if (saving || draft === null) {
			return;
		}
		if (!draft.validate()) {
			void focusFirstInvalid(form);
			return;
		}
		saving = true;
		error = null;
		let id: number;
		try {
			const created = await unwrap(
				api.POST('/api/accounts', {
					body: { ...draft.values(), reason: 'Create manual account' }
				})
			);
			id = created.id;
		} catch (err) {
			error = reasonFor(err);
			saving = false;
			return;
		}
		// Still saving until the next page opens, so another click cannot add it again.
		if (!isGone) {
			await goOn(`/accounts/${id}`);
		}
	}

	onDestroy(() => {
		isGone = true;
	});
</script>

{#if data.state === 'needs-currency'}
	<CurrencySetup onsaved={reload} />
{:else}
	<PageHeader title="Add account" />
	{#if data.state === 'failed'}
		<LoadProblem reason={data.reason} onretry={reload} />
	{:else if draft}
		<form class="ui-form" novalidate onsubmit={save} bind:this={form}>
			<AccountFields {draft} />
			{#if error}
				<Notice tone="error">{error}</Notice>
			{/if}
			<div class="ui-form__actions">
				<Button type="submit" variant="primary">Add account</Button>
				<LinkButton href={upFrom(page.url.pathname)} disabled={saving}>Cancel</LinkButton>
				<SavingNote {saving} />
			</div>
		</form>
	{/if}
{/if}
