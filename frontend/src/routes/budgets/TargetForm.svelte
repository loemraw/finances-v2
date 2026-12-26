<script lang="ts">
	import { onDestroy, onMount, untrack } from 'svelte';
	import { isUnanswered, reasonFor } from '$lib/api/client';
	import { formatMoney, formatMonthName } from '$lib/format';
	import { NUMBER_MESSAGE } from '$lib/input';
	import {
		Button,
		focusFirstInvalid,
		Notice,
		RadioField,
		SavingNote,
		SelectField,
		startOn,
		TextField
	} from '$lib/ui';
	import type { Account } from '../accounts/data';
	import { refreshAfter } from '../transactions/shown';
	import { tellFailure } from '../transactions/unsaved.svelte';
	import {
		groupPlaces,
		placeName,
		plainDirection,
		readTarget,
		saveTarget,
		typedTarget,
		type Line
	} from './data';

	interface Props {
		/** The line to set a target for, or null to choose what it's for. */
		line: Line | null;
		month: string;
		main: string;
		accounts: Account[];
		/** What can be chosen. */
		targetable: string[];
		/** Whether anything on the page is being saved. The page clears it after `onsaved`. */
		busy: boolean;
		/** With what it's for, and a sentence about what was saved, without its full stop. */
		onsaved: (place: string, message: string) => void;
		oncancel: () => void;
	}

	let {
		line,
		month,
		main,
		accounts,
		targetable,
		busy = $bindable(),
		onsaved,
		oncancel
	}: Props = $props();

	const ONLY = 'only';
	const id = $props.id();
	const target = $derived(line?.target ?? null);
	const asset = $derived(target?.amount.asset ?? main);
	const monthName = $derived(formatMonthName(month));

	let place = $state(untrack(() => line?.id ?? ''));
	let typed = $state(
		untrack(() => (line?.target ? typedTarget(line.target.amount.quantity, line.id) : ''))
	);
	let when = $state(untrack(() => (line?.target?.only_month ? ONLY : 'on')));
	let errors = $state<{ place?: string; amount?: string }>({});
	let error = $state<string | null>(null);
	let running = $state<'save' | 'remove' | null>(null);
	let form: HTMLFormElement | undefined = $state();
	let isGone = false;

	const hint = $derived.by(() => {
		const plain =
			plainDirection(place) === 'in'
				? 'Money in. Start with \u2212 for money out.'
				: 'Money out. Start with + for money in.';
		return asset === main ? plain : `In ${asset}. ${plain}`;
	});

	async function send(kind: 'save' | 'remove', amount: string | null) {
		const only_month = when === ONLY;
		const chosen = place;
		const name = placeName(chosen, accounts);
		const months = only_month ? `only in ${monthName}` : `from ${monthName} on`;
		const shown = amount === null ? '' : formatMoney(amount, asset);
		busy = true;
		running = kind;
		error = null;
		try {
			await saveTarget({ id: chosen, month, amount, only_month });
		} catch (err) {
			const failure = { reason: reasonFor(err), isUnclear: isUnanswered(err) };
			const attempt = {
				title: `The target for ${name}`,
				done: `${amount === null ? 'removed' : `set to ${shown}`} ${months}`
			};
			tellFailure(isGone, attempt, failure, (reason) => (error = reason));
			if (!isGone) {
				busy = false;
				running = null;
			} else if (failure.isUnclear) {
				void refreshAfter("It isn't clear whether the target was saved.");
			}
			return;
		}
		const message =
			amount === null
				? `Removed the target for ${name} ${months}`
				: `The target for ${name} is ${shown} ${months}`;
		if (isGone) {
			// For someone who has gone to another month.
			void refreshAfter(`Saved. ${message}.`);
		} else {
			onsaved(chosen, message);
		}
	}

	function save(event: SubmitEvent) {
		event.preventDefault();
		if (busy) {
			return;
		}
		const amount = readTarget(typed, place);
		errors = {
			place: place ? undefined : "Choose what it's for",
			amount: typed.trim() ? (amount === null ? NUMBER_MESSAGE : undefined) : 'Enter an amount'
		};
		if (errors.place || errors.amount) {
			void focusFirstInvalid(form);
			return;
		}
		void send('save', amount);
	}

	onDestroy(() => {
		isGone = true;
	});

	onMount(() => {
		startOn(form?.querySelector<HTMLInputElement | HTMLSelectElement>('select, input'));
	});
</script>

<form class="ui-stack" aria-labelledby="{id}-title" novalidate onsubmit={save} bind:this={form}>
	<h4 id="{id}-title" class="ui-panel__title">
		{line ? `Target for ${placeName(line.id, accounts)}` : 'Add a target'}
	</h4>
	<div class="ui-form__row">
		{#if !line}
			<SelectField
				label="What for"
				options={[{ value: '', label: 'Choose…' }, ...groupPlaces(targetable, accounts)]}
				bind:value={place}
				error={errors.place}
			/>
		{/if}
		<TextField label="Target" mono {hint} bind:value={typed} error={errors.amount} />
		<RadioField
			label="Which months"
			options={[
				{ value: 'on', label: `From ${monthName} on` },
				{ value: ONLY, label: `Only ${monthName}` }
			]}
			bind:value={when}
		/>
	</div>
	{#if error}
		<Notice tone="error">{error}</Notice>
	{/if}
	<div class="ui-form__actions">
		<Button type="submit" variant="primary" disabled={running === 'remove'}>Save</Button>
		<Button disabled={busy} onclick={oncancel}>Cancel</Button>
		{#if target}
			<Button disabled={busy} onclick={() => send('remove', null)}>Remove target</Button>
		{/if}
		<SavingNote saving={running !== null} />
	</div>
</form>
