<script lang="ts">
	import { onMount } from 'svelte';
	import { api, reasonFor, unwrap } from '$lib/api/client';
	import { Button, focusFirstInvalid, Notice } from '$lib/ui';
	import type { Holding } from './data';
	import type { HoldingDraft } from './holding-draft.svelte';
	import HoldingFields from './HoldingFields.svelte';

	interface Props {
		accountId: number;
		draft: HoldingDraft;
		onsaved: (holding: Holding) => void;
		oncancel: () => void;
	}

	let { accountId, draft, onsaved, oncancel }: Props = $props();

	const id = $props.id();
	let error = $state<string | null>(null);
	let form: HTMLFormElement | undefined = $state();
	let saving = false;

	async function save(event: SubmitEvent) {
		event.preventDefault();
		if (saving) {
			return;
		}
		if (!draft.validate()) {
			void focusFirstInvalid(form);
			return;
		}
		saving = true;
		error = null;
		try {
			const holding = await draft.save();
			onsaved(
				await unwrap(
					api.POST('/api/accounts/{account_id}/holdings', {
						params: { path: { account_id: accountId } },
						body: { ...holding, reason: 'Add account holding' }
					})
				)
			);
		} catch (err) {
			error = reasonFor(err);
			saving = false;
		}
	}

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
			<Button type="submit" variant="primary">Save holding</Button>
			<Button onclick={oncancel}>Cancel</Button>
		</div>
	</div>
</form>
