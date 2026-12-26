<script lang="ts">
	import { onDestroy } from 'svelte';
	import { page } from '$app/state';
	import { api, reasonFor, unwrap } from '$lib/api/client';
	import BooksProblem from '$lib/books/BooksProblem.svelte';
	import { goOn, reload } from '$lib/moves';
	import { accountAddress, upFrom } from '$lib/navigation';
	import {
		Button,
		focusFirstInvalid,
		LinkButton,
		LoadProblem,
		Notice,
		PageHeader,
		Reason,
		SavingNote
	} from '$lib/ui';
	import { AccountDraft } from '../account-draft.svelte';
	import AccountFields from '../AccountFields.svelte';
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
		let id: string;
		try {
			const created = await unwrap(api.POST('/api/accounts', { body: draft.created() }));
			id = created.id;
		} catch (err) {
			error = reasonFor(err);
			saving = false;
			return;
		}
		// Still saving until the next page opens, so another click cannot add it again.
		if (!isGone) {
			await goOn(accountAddress(id));
		}
	}

	onDestroy(() => {
		isGone = true;
	});
</script>

<PageHeader title="Add account" />

<BooksProblem problem={data.problem} />

{#if data.state === 'failed'}
	{#if data.reason !== data.problem}
		<LoadProblem reason={data.reason} onretry={reload} />
	{/if}
{:else if draft}
	<form class="ui-form" novalidate onsubmit={save} bind:this={form}>
		<AccountFields {draft} />
		{#if error}
			<Notice tone="error"><Reason reason={error} /></Notice>
		{/if}
		<div class="ui-form__actions">
			<Button type="submit" variant="primary">Add account</Button>
			<LinkButton href={upFrom(page.url.pathname)} disabled={saving}>Cancel</LinkButton>
			<SavingNote {saving} />
		</div>
	</form>
{/if}
