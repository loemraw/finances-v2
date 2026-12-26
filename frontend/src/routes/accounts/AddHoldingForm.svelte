<script lang="ts">
	import { onDestroy, onMount } from 'svelte';
	import { reasonFor } from '$lib/api/client';
	import { Button, focusFirstInvalid, Notice, Reason, SavingNote, startOn } from '$lib/ui';
	import { saveUpdate } from './data';
	import type { HoldingDraft } from './holding-draft.svelte';
	import HoldingFields from './HoldingFields.svelte';

	interface Props {
		accountId: string;
		draft: HoldingDraft;
		/** Whether anything on the page is being saved. The page clears it after `onsaved`. */
		busy: boolean;
		onsaved: (asset: string) => void;
		oncancel: () => void;
	}

	let { accountId, draft, busy = $bindable(), onsaved, oncancel }: Props = $props();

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
		const values = draft.values();
		try {
			const { account } = await saveUpdate(accountId, values);
			// The books may already know the asset, spelled in another way.
			const typed = values.asset.toLowerCase();
			const added = account.holdings.find(({ asset }) => asset.toLowerCase() === typed);
			if (!isGone) {
				onsaved(added?.asset ?? values.asset);
			}
		} catch (err) {
			if (!isGone) {
				error = reasonFor(err);
				busy = saving = false;
			}
		}
	}

	onDestroy(() => {
		isGone = true;
	});

	onMount(() => {
		startOn(form?.querySelector('select'));
	});
</script>

<form class="ui-panel" aria-labelledby="{id}-title" novalidate onsubmit={save} bind:this={form}>
	<div class="ui-form">
		<h2 id="{id}-title" class="ui-panel__title">Add holding</h2>
		<HoldingFields {draft} />
		{#if error}
			<Notice tone="error"><Reason reason={error} /></Notice>
		{/if}
		<div class="ui-form__actions">
			<Button type="submit" variant="primary" disabled={busy && !saving}>Save holding</Button>
			<Button disabled={busy} onclick={oncancel}>Cancel</Button>
			<SavingNote {saving} />
		</div>
	</div>
</form>
