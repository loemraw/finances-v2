<script lang="ts">
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import { untrack } from 'svelte';
	import { api, ApiError, reasonFor, unwrap, type Schemas } from '$lib/api/client';
	import { Button, focusFirstInvalid, LinkButton, Notice, PageHeader, TextField } from '$lib/ui';
	import { AccountDraft } from '../../account-draft.svelte';
	import AccountFields from '../../AccountFields.svelte';
	import AccountNotFound from '../../AccountNotFound.svelte';
	import { parseId, type Account } from '../../data';
	import LoadProblem from '../../LoadProblem.svelte';

	let account = $state.raw<Account | null>(null);
	let draft = $state.raw<AccountDraft | null>(null);
	let notFound = $state(false);
	let loadError = $state<string | null>(null);
	let error = $state<string | null>(null);
	let form: HTMLFormElement | undefined = $state();
	let saving = false;

	async function load() {
		const id = parseId(page.params.id);
		account = null;
		loadError = null;
		notFound = id === null;
		if (id === null) {
			return;
		}
		try {
			const loaded = await unwrap(
				api.GET('/api/accounts/{account_id}', { params: { path: { account_id: id } } })
			);
			draft = new AccountDraft(loaded);
			account = loaded;
		} catch (err) {
			if (err instanceof ApiError && err.status === 404) {
				notFound = true;
			} else {
				loadError = reasonFor(err);
			}
		}
	}

	async function update(changes: Partial<Schemas['AccountUpdateIn']>, next: string) {
		if (saving || account === null) {
			return;
		}
		saving = true;
		error = null;
		try {
			await unwrap(
				api.PATCH('/api/accounts/{account_id}', {
					params: { path: { account_id: account.id } },
					body: { reason: 'Update account', ...changes }
				})
			);
			await goto(next);
		} catch (err) {
			error = reasonFor(err);
			saving = false;
		}
	}

	function save(event: SubmitEvent) {
		event.preventDefault();
		if (account === null || draft === null) {
			return;
		}
		if (!draft.validate()) {
			void focusFirstInvalid(form);
			return;
		}
		void update(
			{ ...draft.values(), notes: draft.notes.trim() || null },
			`/accounts/${account.id}`
		);
	}

	function archive() {
		void update({ status: 'archived', reason: 'Archive account' }, '/accounts');
	}

	$effect(() => {
		void page.params.id;
		untrack(() => void load());
	});
</script>

{#if notFound}
	<AccountNotFound />
{:else}
	<PageHeader title="Edit account" />
	{#if loadError}
		<LoadProblem reason={loadError} onretry={load} />
	{:else if !account || !draft}
		<p class="ui-loading">Loading…</p>
	{:else if account.status === 'archived'}
		<div class="ui-stack">
			<Notice>{account.name} is archived. Unarchive it before changing it.</Notice>
			<p><a href="/accounts/{account.id}" class="ui-inline-link">{account.name}</a></p>
		</div>
	{:else}
		<form class="ui-form" novalidate onsubmit={save} bind:this={form}>
			<AccountFields {draft} />
			<TextField label="Notes" qualifier="optional" multiline bind:value={draft.notes} />
			{#if error}
				<Notice tone="error">{error}</Notice>
			{/if}
			<div class="ui-form__actions">
				<Button type="submit" variant="primary">Save changes</Button>
				<LinkButton href="/accounts/{account.id}">Cancel</LinkButton>
				<Button class="ui-form__aside" onclick={archive}>Archive account</Button>
			</div>
		</form>
	{/if}
{/if}
