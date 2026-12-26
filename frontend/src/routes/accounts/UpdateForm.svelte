<script lang="ts">
	import { onDestroy, onMount, untrack } from 'svelte';
	import { reasonFor } from '$lib/api/client';
	import { formatRecentDate } from '$lib/format';
	import {
		isPastOrToday,
		NUMBER_MESSAGE,
		parseAmount,
		parseQuantity,
		quantityProblem,
		today
	} from '$lib/input';
	import {
		Button,
		focusFirstInvalid,
		Notice,
		Reason,
		SavingNote,
		startOn,
		TextField
	} from '$lib/ui';
	import { MAX_LENGTH, saveUpdate, SIGN_HINT, type Holding } from './data';

	interface Props {
		accountId: string;
		holding: Holding;
		main: string | null;
		/** Start on the price, for someone who came here to add one. */
		startOnPrice?: boolean;
		/** What the bank says, to start from instead of what the books have. */
		said?: { quantity: string; day: string };
		/** Whether anything on the page is being saved. The page clears it after `onsaved`. */
		busy: boolean;
		/** With the day it was saved for, and whether something newer stays current. */
		onsaved: (saved: { day: string; newer: boolean }) => void;
		oncancel: () => void;
	}

	let {
		accountId,
		holding,
		main,
		startOnPrice = false,
		said,
		busy = $bindable(),
		onsaved,
		oncancel
	}: Props = $props();

	// The figures the form opened with. The page may reload the current ones while it is open.
	const opened = untrack(() => ({ quantity: holding.quantity, price: holding.price ?? '' }));

	let quantity = $state(untrack(() => said?.quantity ?? opened.quantity));
	let newPrice = $state(opened.price);
	let day = $state(untrack(() => said?.day ?? today()));
	let note = $state('');
	let errors = $state<{ quantity?: string; price?: string; day?: string }>({});
	let error = $state<string | null>(null);
	let form: HTMLFormElement | undefined = $state();
	let saving = $state(false);
	let isGone = false;

	const id = $props.id();
	const name = $derived(holding.asset);
	/** Prices are given in the main asset, so without one there are none. */
	const isPriced = $derived(main !== null && holding.asset !== main);
	const priceHint = $derived(
		`${holding.price_date ? `Last set ${formatRecentDate(holding.price_date)}. ` : ''}Used in every account that holds ${name}.`
	);

	function priceProblem(): string | undefined {
		if (!isPriced) {
			return undefined;
		}
		if (!newPrice.trim()) {
			return opened.price ? 'Enter a price' : undefined;
		}
		return parseAmount(newPrice) === null ? NUMBER_MESSAGE : undefined;
	}

	async function save(event: SubmitEvent) {
		event.preventDefault();
		if (busy) {
			return;
		}
		errors = {
			quantity: quantityProblem(quantity),
			price: priceProblem(),
			day: isPastOrToday(day) ? undefined : "Choose a date that isn't in the future"
		};
		if (errors.quantity || errors.price || errors.day) {
			void focusFirstInvalid(form);
			return;
		}

		const typedQuantity = parseQuantity(quantity);
		const typedPrice = isPriced ? parseAmount(newPrice) : null;
		const price = typedPrice === opened.price ? null : typedPrice;
		// Saving without any change says that the quantity is still right.
		const isOnlyPrice = price !== null && typedQuantity === opened.quantity;
		const savedDay = day;

		busy = saving = true;
		error = null;
		try {
			const { newer } = await saveUpdate(accountId, {
				asset: holding.asset,
				quantity: isOnlyPrice ? undefined : (typedQuantity ?? undefined),
				price: price ?? undefined,
				date: savedDay,
				note: note.trim() || undefined
			});
			if (!isGone) {
				onsaved({ day: savedDay, newer });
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
		const inputs = form?.querySelectorAll<HTMLInputElement>('input');
		startOn(inputs?.[startOnPrice && isPriced ? 1 : 0]);
	});
</script>

<form
	class="ui-panel ui-stack"
	aria-labelledby="{id}-title"
	novalidate
	onsubmit={save}
	bind:this={form}
>
	<h2 id="{id}-title" class="ui-panel__title">Update {name}</h2>
	<div class="ui-form__row">
		<TextField
			label="Quantity"
			mono
			hint={isPriced ? undefined : SIGN_HINT}
			bind:value={quantity}
			error={errors.quantity}
		/>
		{#if isPriced}
			<TextField
				label="Price of one ({main})"
				mono
				inputmode="decimal"
				hint={priceHint}
				bind:value={newPrice}
				error={errors.price}
			/>
		{/if}
		<TextField label="As of" type="date" max={today()} bind:value={day} error={errors.day} />
		<TextField
			label="Note"
			qualifier="optional"
			class="ui-field--grow"
			maxlength={MAX_LENGTH.note}
			bind:value={note}
		/>
	</div>
	{#if error}
		<Notice tone="error"><Reason reason={error} /></Notice>
	{/if}
	<div class="ui-form__actions">
		<Button type="submit" variant="primary" disabled={busy && !saving}>Save</Button>
		<Button disabled={busy} onclick={oncancel}>Cancel</Button>
		<SavingNote {saving} />
	</div>
</form>
