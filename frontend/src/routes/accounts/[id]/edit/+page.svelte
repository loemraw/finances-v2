<script lang="ts">
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import { onDestroy, untrack } from 'svelte';
	import { api, ApiError, reasonFor, unwrap, type Schemas } from '$lib/api/client';
	import { Button, focusFirstInvalid, LinkButton, Notice, PageHeader, TextField } from '$lib/ui';
	import { AccountDraft } from '../../account-draft.svelte';
	import AccountFields from '../../AccountFields.svelte';
	import AccountNotFound from '../../AccountNotFound.svelte';
	import { MAX_LENGTH, parseId, type Account } from '../../data';
	import LoadProblem from '../../LoadProblem.svelte';
	import SavingNote from '../../SavingNote.svelte';

	let account = $state.raw<Account | null>(null);
	let draft = $state.raw<AccountDraft | null>(null);
	let notFound = $state(false);
	let loadError = $state<string | null>(null);
	let error = $state<string | null>(null);
	let form: HTMLFormElement | undefined = $state();
	let running = $state<'save' | 'archive' | null>(null);
	let isGone = false;

	async function load() {
		const id = parseId(page.params.id);
		account = null;
		running = null;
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

	async function update(
		kind: 'save' | 'archive',
		changes: Partial<Schemas['AccountUpdateIn']>,
		next: string
	) {
		if (running || account === null) {
			return;
		}
		const id = account.id;
		running = kind;
		error = null;
		try {
			await unwrap(
				api.PATCH('/api/accounts/{account_id}', {
					params: { path: { account_id: id } },
					body: { reason: 'Update account', ...changes }
				})
			);
			if (!isGone && account?.id === id) {
				await goto(next);
			}
		} catch (err) {
			if (account?.id === id) {
				error = reasonFor(err);
				running = null;
			}
		}
	}

	function save(event: SubmitEvent) {
		event.preventDefault();
		if (running || account === null || draft === null) {
			return;
		}
		if (!draft.validate()) {
			void focusFirstInvalid(form);
			return;
		}
		void update(
			'save',
			{ ...draft.values(), notes: draft.notes.trim() || null },
			`/accounts/${account.id}`
		);
	}

	function archive() {
		void update('archive', { status: 'archived', reason: 'Archive account' }, '/accounts');
	}

	onDestroy(() => {
		isGone = true;
	});

	$effect(() => {
		void page.params.id;
		untrack(() => void load());
	});
</script>

{#if notFound}
	<AccountNotFound />
{:else}
	<PageHeader title="Edit account" back={{ label: 'All accounts', href: '/accounts' }} />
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
			<TextField
				label="Notes"
				qualifier="optional"
				multiline
				maxlength={MAX_LENGTH.notes}
				bind:value={draft.notes}
			/>
			{#if error}
				<Notice tone="error">{error}</Notice>
			{/if}
			<div class="ui-form__actions">
				<Button type="submit" variant="primary" disabled={running === 'archive'}
					>Save changes</Button
				>
				<LinkButton href="/accounts/{account.id}" disabled={running !== null}>Cancel</LinkButton>
				<SavingNote saving={running === 'save'} />
			</div>
			<div class="ui-form__apart">
				<p>Archived accounts don't count in net worth.</p>
				<div class="ui-form__actions">
					<Button disabled={running === 'save'} onclick={archive}>Archive account</Button>
					<SavingNote saving={running === 'archive'} />
				</div>
			</div>
		</form>
	{/if}
{/if}
