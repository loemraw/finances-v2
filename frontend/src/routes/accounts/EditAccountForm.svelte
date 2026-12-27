<script lang="ts">
	import { onDestroy, untrack } from 'svelte';
	import { page } from '$app/state';
	import { api, reasonFor, unwrap, type Schemas } from '$lib/api/client';
	import { today } from '$lib/input';
	import { goOn } from '$lib/moves';
	import { accountAddress, upFrom } from '$lib/navigation';
	import { Button, focusFirstInvalid, LinkButton, Notice, Reason, SavingNote } from '$lib/ui';
	import { AccountDraft } from './account-draft.svelte';
	import AccountFields from './AccountFields.svelte';
	import type { Account } from './data';
	import type { EditData } from './pages';

	let { account, banks, categories }: EditData = $props();

	const draft = untrack(() => new AccountDraft(banks, account));
	let error = $state<string | null>(null);
	let form: HTMLFormElement | undefined = $state();
	let running = $state<'save' | 'archive' | null>(null);
	let isGone = false;

	async function update(
		kind: 'save' | 'archive',
		changes: Schemas['AccountUpdateIn'],
		next: (account: Account) => string
	) {
		if (running) {
			return;
		}
		running = kind;
		error = null;
		let changed: Account;
		try {
			changed = await unwrap(
				api.PATCH('/api/account', { params: { query: { id: account.id } }, body: changes })
			);
		} catch (err) {
			error = reasonFor(err);
			running = null;
			return;
		}
		if (!isGone) {
			await goOn(next(changed));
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
		// A new name or bank also gives it another address.
		void update('save', draft.changes(), ({ id }) => accountAddress(id));
	}

	function archive() {
		void update('archive', { closed: today() }, () => '/accounts');
	}

	onDestroy(() => {
		isGone = true;
	});
</script>

<form class="ui-form" novalidate onsubmit={save} bind:this={form}>
	<AccountFields {draft} {categories} />
	{#if error}
		<Notice tone="error"><Reason reason={error} /></Notice>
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
