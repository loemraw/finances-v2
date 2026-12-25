<script lang="ts">
	import { onDestroy } from 'svelte';
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import { api, reasonFor, unwrap } from '$lib/api/client';
	import { upFrom } from '$lib/navigation';
	import { Button, focusFirstInvalid, LinkButton, Notice, PageHeader } from '$lib/ui';
	import { AccountDraft } from '../account-draft.svelte';
	import AccountFields from '../AccountFields.svelte';
	import CurrencySetup from '../CurrencySetup.svelte';
	import LoadProblem from '../LoadProblem.svelte';
	import { loadNewPage } from '../pages';
	import SavingNote from '../SavingNote.svelte';
	import type { PageProps } from './$types';

	let { data }: PageProps = $props();

	let shown = $derived(data);
	const draft = $derived(shown.state === 'ready' ? new AccountDraft(shown.banks) : null);
	let error = $state<string | null>(null);
	let form: HTMLFormElement | undefined = $state();
	let saving = $state(false);
	let isGone = false;

	async function reload() {
		shown = await loadNewPage();
	}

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
			await goto(`/accounts/${id}`, { invalidateAll: true });
		}
	}

	onDestroy(() => {
		isGone = true;
	});
</script>

{#if shown.state === 'needs-currency'}
	<CurrencySetup onsaved={reload} />
{:else}
	<PageHeader title="Add account" />
	{#if shown.state === 'failed'}
		<LoadProblem reason={shown.reason} onretry={reload} />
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
