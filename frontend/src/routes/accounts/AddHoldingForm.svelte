<script lang="ts">
	import { onDestroy, onMount } from 'svelte';
	import { api, unwrap } from '$lib/api/client';
	import { Button, focusFirstInvalid, Notice } from '$lib/ui';
	import type { Holding } from './data';
	import type { HoldingDraft } from './holding-draft.svelte';
	import HoldingFields from './HoldingFields.svelte';
	import SavingNote from './SavingNote.svelte';

	interface Props {
		accountId: number;
		draft: HoldingDraft;
		/** Whether anything on the page is being saved. The page clears it after `onsaved`. */
		busy: boolean;
		/** Saving failed after storing or removing an asset or price, which the page may show. */
		onpartlysaved: () => Promise<void>;
		onsaved: (holding: Holding) => void;
		oncancel: () => void;
	}

	let { accountId, draft, busy = $bindable(), onpartlysaved, onsaved, oncancel }: Props = $props();

	const id = $props.id();
	let error = $state<string | null>(null);
	let form: HTMLFormElement | undefined = $state();
	let saving = $state(false);
	let isGone = false;

	async function save(event: SubmitEvent) {
		event.preventDefault();
		if (busy) {
			return;
		}
		if (!draft.validate()) {
			void focusFirstInvalid(form);
			return;
		}
		busy = saving = true;
		error = null;
		const hadSavedPart = draft.hasSavedPart;
		try {
			const holding = await draft.save();
			const saved = await unwrap(
				api.POST('/api/accounts/{account_id}/holdings', {
					params: { path: { account_id: accountId } },
					body: { ...holding, reason: 'Add account holding' }
				})
			);
			if (!isGone) {
				onsaved(saved);
			}
		} catch (err) {
			if (!isGone && (hadSavedPart || draft.hasSavedPart)) {
				await onpartlysaved();
			}
			if (!isGone) {
				error = draft.explain(err, 'holding');
				busy = saving = false;
			}
		}
	}

	onDestroy(() => {
		isGone = true;
	});

	onMount(() => {
		form?.querySelector('select')?.focus();
	});
</script>

<form class="ui-panel" aria-labelledby="{id}-title" novalidate onsubmit={save} bind:this={form}>
	<div class="ui-form">
		<h2 id="{id}-title" class="ui-panel__title">Add holding</h2>
		<HoldingFields {draft} />
		{#if error}
			<Notice tone="error">{error}</Notice>
		{/if}
		<div class="ui-form__actions">
			<Button type="submit" variant="primary" disabled={busy && !saving}>Save holding</Button>
			<Button disabled={busy} onclick={oncancel}>Cancel</Button>
			<SavingNote {saving} />
		</div>
	</div>
</form>
