<script lang="ts">
	import { formatMoney, formatMonthName } from '$lib/format';
	import { NUMBER_MESSAGE, parseAmount } from '$lib/input';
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
	import { formTitle, groupPlaces, placeName, type Target } from './data';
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

	/** Save it, or remove the target if the amount is null. */
	async function send(amount: string | null) {
		await draft.send(month, amount, {
			name: placeName(draft.place, accounts),
			amount: amount === null ? '' : formatMoney(amount, asset),
			months: draft.when === ONLY ? `for ${monthName} only` : `from ${monthName} on`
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
		const amount = parseAmount(draft.typed);
		draft.errors = {
			place: draft.place ? undefined : "Choose what it's for",
			amount: draft.typed.trim()
				? amount === null
					? /^[-−]/.test(draft.typed.trim())
						? 'Enter zero or a positive amount'
						: NUMBER_MESSAGE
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
		{formTitle(draft.line, draft.editing, accounts)}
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
		<TextField
			label="Budgeted"
			mono
			inputmode="decimal"
			hint="In {asset}. Enter 0 to include it without budgeting any money."
			bind:value={draft.typed}
			error={draft.errors.amount}
		/>
		<RadioField
			label="Which months"
			options={[
				{ value: ONLY, label: `Only ${monthName}` },
				{ value: 'on', label: `From ${monthName} on` }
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
			<Button data-remove disabled={busy} onclick={() => send(null)}>Remove from budget</Button>
		{/if}
		<SavingNote saving={draft.running !== null} />
	</div>
</form>
