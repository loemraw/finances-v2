<script lang="ts">
	import { onDestroy, untrack } from 'svelte';
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import { api, reasonFor, unwrap, type Schemas } from '$lib/api/client';
	import { upFrom } from '$lib/navigation';
	import { Button, focusFirstInvalid, LinkButton, Notice } from '$lib/ui';
	import { AccountDraft } from './account-draft.svelte';
	import AccountFields from './AccountFields.svelte';
	import type { Account } from './data';
	import SavingNote from './SavingNote.svelte';

	let { account, banks }: { account: Account; banks: string[] } = $props();

	const draft = untrack(() => new AccountDraft(banks, account));
	let error = $state<string | null>(null);
	let form: HTMLFormElement | undefined = $state();
	let running = $state<'save' | 'archive' | null>(null);
	let isGone = false;

	async function update(
		kind: 'save' | 'archive',
		changes: Partial<Schemas['AccountUpdateIn']>,
		next: string
	) {
		if (running) {
			return;
		}
		running = kind;
		error = null;
		try {
			await unwrap(
				api.PATCH('/api/accounts/{account_id}', {
					params: { path: { account_id: account.id } },
					body: { reason: 'Update account', ...changes }
				})
			);
		} catch (err) {
			error = reasonFor(err);
			running = null;
			return;
		}
		if (!isGone) {
			await goto(next, { invalidateAll: true });
		}
	}

	function save(event: SubmitEvent) {
		event.preventDefault();
		if (running) {
			return;
		}
		if (!draft.validate()) {
			void focusFirstInvalid(form);
			return;
		}
		void update('save', draft.values(), `/accounts/${account.id}`);
	}

	function archive() {
		void update('archive', { status: 'archived', reason: 'Archive account' }, '/accounts');
	}

	onDestroy(() => {
		isGone = true;
	});
</script>

<form class="ui-form" novalidate onsubmit={save} bind:this={form}>
	<AccountFields {draft} />
	{#if error}
		<Notice tone="error">{error}</Notice>
	{/if}
	<div class="ui-form__actions">
		<Button type="submit" variant="primary" disabled={running === 'archive'}>Save changes</Button>
		<LinkButton href={upFrom(page.url.pathname)} disabled={running !== null}>Cancel</LinkButton>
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
