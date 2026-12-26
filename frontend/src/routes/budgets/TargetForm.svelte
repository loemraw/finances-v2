<script lang="ts">
	import { formatMoney, formatMonthName } from '$lib/format';
	import { NUMBER_MESSAGE } from '$lib/input';
	import {
		Button,
		focusFirstInvalid,
		focusLost,
		Notice,
		RadioField,
		SavingNote,
		SelectField,
		TextField
	} from '$lib/ui';
	import type { Account } from '../accounts/data';
	import SaveFailure from '../transactions/SaveFailure.svelte';
	import { groupPlaces, placeName, plainDirection, readTarget, type Target } from './data';
	import { ONLY, type TargetDraft } from './target-draft.svelte';

	interface Props {
		draft: TargetDraft;
		/** What it has already. */
		target: Target | null;
		month: string;
		main: string;
		accounts: Account[];
		/** What can be chosen. */
		targetable: string[];
		/** Whether anything on the page is being saved. */
		busy: boolean;
		oncancel: () => void;
	}

	let { draft, target, month, main, accounts, targetable, busy, oncancel }: Props = $props();

	const id = $props.id();
	const asset = $derived(target?.amount.asset ?? main);
	const monthName = $derived(formatMonthName(month));

	let form: HTMLFormElement | undefined = $state();

	const hint = $derived.by(() => {
		const plain =
			plainDirection(draft.place) === 'in'
				? 'Money in. Start with \u2212 for money out.'
				: 'Money out. Start with + for money in.';
		return asset === main ? plain : `In ${asset}. ${plain}`;
	});

	/** Save it, or remove the target if the amount is null. */
	async function send(amount: string | null) {
		await draft.send(month, amount, {
			name: placeName(draft.place, accounts),
			amount: amount === null ? '' : formatMoney(amount, asset),
			months: draft.when === ONLY ? `only in ${monthName}` : `from ${monthName} on`
		});
		if (draft.failed) {
			// A button that can't be pressed loses the focus.
			await focusLost(() => form?.querySelector<HTMLElement>('[data-remove]'));
		}
	}

	function save(event: SubmitEvent) {
		event.preventDefault();
		if (busy) {
			return;
		}
		const amount = readTarget(draft.typed, draft.place);
		draft.errors = {
			place: draft.place ? undefined : "Choose what it's for",
			amount: draft.typed.trim()
				? amount === null
					? NUMBER_MESSAGE
					: undefined
				: 'Enter an amount'
		};
		if (draft.errors.place || draft.errors.amount) {
			void focusFirstInvalid(form);
			return;
		}
		void send(amount);
	}
</script>

<form class="ui-stack" aria-labelledby="{id}-title" novalidate onsubmit={save} bind:this={form}>
	<h4 id="{id}-title" class="ui-panel__title">
		{draft.line === null ? 'Add a target' : `Target for ${placeName(draft.line, accounts)}`}
	</h4>
	<div class="ui-form__row">
		{#if draft.line === null}
			<SelectField
				label="What for"
				options={[{ value: '', label: 'Choose…' }, ...groupPlaces(targetable, accounts)]}
				bind:value={draft.place}
				error={draft.errors.place}
			/>
		{/if}
		<TextField label="Target" mono {hint} bind:value={draft.typed} error={draft.errors.amount} />
		<RadioField
			label="Which months"
			options={[
				{ value: 'on', label: `From ${monthName} on` },
				{ value: ONLY, label: `Only ${monthName}` }
			]}
			bind:value={draft.when}
		/>
	</div>
	{#if draft.failed}
		<Notice tone="error"><SaveFailure {...draft.failed} /></Notice>
	{/if}
	<div class="ui-form__actions">
		<Button type="submit" variant="primary" disabled={draft.running === 'remove'}>Save</Button>
		<Button disabled={busy} onclick={oncancel}>Cancel</Button>
		{#if target}
			<Button data-remove disabled={busy} onclick={() => send(null)}>Remove target</Button>
		{/if}
		<SavingNote saving={draft.running !== null} />
	</div>
</form>
