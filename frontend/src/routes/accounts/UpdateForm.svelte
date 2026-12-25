<script lang="ts">
	import { onDestroy, onMount, untrack } from 'svelte';
	import { api, reasonFor, unwrap } from '$lib/api/client';
	import { formatRecentDate } from '$lib/format';
	import {
		amountProblem,
		dayOf,
		isPastOrToday,
		momentFor,
		NUMBER_MESSAGE,
		parseAmount,
		withoutSign,
		withSide,
		type Side
	} from '$lib/input';
	import { Button, focusFirstInvalid, Notice, RadioGroup, TextField } from '$lib/ui';
	import {
		MAX_LENGTH,
		shortName,
		SIDES,
		type Asset,
		type AssetRate,
		type Holding,
		type HoldingValuation,
		type Snapshot
	} from './data';
	import SavingNote from './SavingNote.svelte';

	interface Props {
		holding: Holding;
		price: HoldingValuation | undefined;
		currency: Asset;
		/** What to choose under "Do you own it or owe it?" to start with. */
		initialSide: Side;
		/** Start on the price, for someone who came here to add one. */
		startOnPrice?: boolean;
		/** Whether anything on the page is being saved. The page clears it after `onsaved`. */
		busy: boolean;
		/** The quantity was saved and the price was not, so the form stays open. */
		onpartlysaved: () => Promise<void>;
		onsaved: (saved: { snapshot: Snapshot | null; rate: AssetRate | null }) => void;
		oncancel: () => void;
	}

	let {
		holding,
		price,
		currency,
		initialSide,
		startOnPrice = false,
		busy = $bindable(),
		onpartlysaved,
		onsaved,
		oncancel
	}: Props = $props();

	// The figures the form opened with. The page may reload the current ones while it is open.
	const opened = untrack(() => ({
		quantity: holding.quantity,
		price: price?.rate ?? '',
		side: initialSide
	}));

	let quantity = $state(withoutSign(opened.quantity));
	let side = $state(opened.side);
	let newPrice = $state(opened.price);
	let day = $state(dayOf(new Date()));
	let note = $state('');
	let errors = $state<{ quantity?: string; price?: string; day?: string }>({});
	let error = $state<string | null>(null);
	let form: HTMLFormElement | undefined = $state();
	let saving = $state(false);
	let isGone = false;
	let saved: { quantity: string; day: string; snapshot: Snapshot } | null = null;

	const id = $props.id();
	const name = $derived(shortName(holding.asset));
	const isPriced = $derived(holding.asset.id !== currency.id && !holding.asset.is_unknown);
	const priceHint = $derived(
		`${price?.rate_as_of ? `Last set ${formatRecentDate(price.rate_as_of)}. ` : ''}Used in every account that holds ${name}.`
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
			quantity: amountProblem(quantity),
			price: priceProblem(),
			day: isPastOrToday(day) ? undefined : "Choose a date that isn't in the future"
		};
		if (errors.quantity || errors.price || errors.day) {
			void focusFirstInvalid(form);
			return;
		}

		// Read everything first, so that typing while this runs changes nothing.
		const signed = withSide(parseAmount(quantity) ?? '', side);
		const rate = isPriced ? parseAmount(newPrice) : null;
		const priceEdited = rate !== null && rate !== opened.price;
		const quantityEdited = signed !== opened.quantity;
		const typed = { day, note: note.trim() || null };
		const quantityMoment = momentFor(typed.day, holding.as_of);
		const priceMoment = momentFor(typed.day, price?.rate_as_of ?? null);

		busy = saving = true;
		error = null;
		let failure = '';
		try {
			// Once this form has saved a quantity, send it again only if it or its date has changed.
			const sendsQuantity = saved
				? saved.quantity !== signed || saved.day !== typed.day
				: quantityEdited || !priceEdited;
			if (sendsQuantity) {
				const snapshot = await unwrap(
					api.POST('/api/accounts/{account_id}/holdings/{holding_id}/snapshots', {
						params: { path: { account_id: holding.account_id, holding_id: holding.id } },
						body: {
							quantity: signed,
							as_of: quantityMoment,
							note: typed.note,
							reason: 'Record holding snapshot'
						}
					})
				);
				saved = { quantity: signed, day: typed.day, snapshot };
			}
			let savedRate: AssetRate | null = null;
			if (priceEdited) {
				failure = saved ? "The quantity was saved, but the price wasn't: " : '';
				savedRate = await unwrap(
					api.POST('/api/assets/{asset_id}/rates', {
						params: { path: { asset_id: holding.asset.id } },
						body: {
							rate,
							quote_asset_id: currency.id,
							as_of: priceMoment,
							note: typed.note,
							reason: 'Record asset rate'
						}
					})
				);
			}
			if (!isGone) {
				onsaved({ snapshot: saved?.snapshot ?? null, rate: savedRate });
			}
		} catch (err) {
			if (!isGone && failure) {
				await onpartlysaved();
			}
			if (!isGone) {
				error = failure + reasonFor(err);
				busy = saving = false;
			}
		}
	}

	onDestroy(() => {
		isGone = true;
	});

	onMount(() => {
		const inputs = form?.querySelectorAll<HTMLInputElement>('input:not([type="radio"])');
		inputs?.[startOnPrice && isPriced ? 1 : 0]?.focus();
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
			inputmode="decimal"
			hint={holding.as_of ? `Last set ${formatRecentDate(holding.as_of)}.` : undefined}
			bind:value={quantity}
			error={errors.quantity}
		/>
		<RadioGroup label="Do you own it or owe it?" options={SIDES} bind:value={side} />
		{#if isPriced}
			<TextField
				label={currency.symbol ? `Price of one (${currency.symbol})` : 'Price of one'}
				mono
				inputmode="decimal"
				hint={priceHint}
				bind:value={newPrice}
				error={errors.price}
			/>
		{/if}
		<TextField
			label="As of"
			type="date"
			max={dayOf(new Date())}
			bind:value={day}
			error={errors.day}
		/>
		<TextField
			label="Note"
			qualifier="optional"
			class="ui-field--grow"
			maxlength={MAX_LENGTH.note}
			bind:value={note}
		/>
	</div>
	{#if error}
		<Notice tone="error">{error}</Notice>
	{/if}
	<div class="ui-form__actions">
		<Button type="submit" variant="primary" disabled={busy && !saving}>Save</Button>
		<Button disabled={busy} onclick={oncancel}>Cancel</Button>
		<SavingNote {saving} />
	</div>
</form>
