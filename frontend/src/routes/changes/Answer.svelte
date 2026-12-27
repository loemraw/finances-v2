<script lang="ts">
	import { formatGain, formatMoney, formatRecentDate, isVisible } from '$lib/format';
	import { addDays } from '$lib/days';
	import { reload } from '$lib/moves';
	import { LoadProblem } from '$lib/ui';
	import MissingPrices from '../budgets/MissingPrices.svelte';
	import ChangedSince from './ChangedSince.svelte';
	import DaysTable from './DaysTable.svelte';
	import MoneyTable from './MoneyTable.svelte';
	import PricesTable from './PricesTable.svelte';
	import WorthLine from './WorthLine.svelte';
	import { placeName } from '../budgets/data';
	import { LISTED, periodWords, type ChangesData } from './data';

	let { data }: { data: ChangesData } = $props();

	const id = $props.id();
	const { today, since, until, of, main, assets, accounts } = $derived(data);
	const change = $derived('value' in data.change ? data.change.value : null);
	const days = $derived('value' in data.days ? data.days.value : null);
	/** What got its first price is in the change, and the table of prices says so. */
	const unpriced = $derived.by(() => {
		const priced = change?.prices.reasons.filter((r) => r.is_first).map((r) => r.asset) ?? [];
		return change?.change.missing.filter((asset) => !priced.includes(asset)) ?? [];
	});
	const name = $derived(of === null ? 'Net worth' : placeName(of, accounts));
	const isDay = $derived(addDays(since, 1) === until);
	const money = (amount: string | null) =>
		amount === null ? 'No price' : formatMoney(amount, main);
</script>

{#if change}
	<div class="ui-answer">
		<h2 class="ui-answer__change" tabindex="-1" data-answer>
			{#if change.change.value === null}
				No price
			{:else}
				<strong class="ui-answer__figure">{formatGain(change.change.value, main)}</strong>
			{/if}
			{periodWords(since, until, today)}
		</h2>
		<p>
			<span class="ui-amount">{money(change.start.value)}</span>
			{until === today ? 'then' : isDay ? 'the day before' : `on ${formatRecentDate(since)}`},
			<span class="ui-amount">{money(change.end.value)}</span>
			{until === today ? 'now' : isDay ? 'at the end of it' : `on ${formatRecentDate(until)}`}
		</p>
		{#if unpriced.length > 0}
			<p class="ui-answer__note"><MissingPrices missing={unpriced} {assets} /></p>
		{/if}
	</div>
{:else if 'reason' in data.change}
	<div class="ui-answer"><LoadProblem reason={data.change.reason} onretry={reload} /></div>
{/if}

{#if days}
	<WorthLine {name} {days} {main} {since} {until} {of} />
{/if}

{#if change}
	<section class="ui-budget" aria-labelledby="{id}-money">
		<div class="ui-total">
			<h3 id="{id}-money" class="ui-section__title">Money</h3>
			<strong class="ui-total__figure">{formatGain(change.money.total, main)}</strong>
		</div>
		{#if change.money.reasons.length > 0}
			<MoneyTable reasons={change.money.reasons} {main} {accounts} />
		{:else}
			<p>
				{unpriced.length > 0
					? 'Nothing that has a price came in or went out.'
					: 'No money came in or went out.'}
			</p>
		{/if}
	</section>

	<section class="ui-budget" aria-labelledby="{id}-prices">
		<div class="ui-total">
			<h3 id="{id}-prices" class="ui-section__title">Prices</h3>
			<strong class="ui-total__figure">{formatGain(change.prices.total, main)}</strong>
		</div>
		{#if change.prices.reasons.length > 0}
			<PricesTable reasons={change.prices.reasons} {main} {assets} />
		{:else}
			<p>Prices changed nothing.</p>
		{/if}
	</section>

	{#if change.not_explained !== null && isVisible(change.not_explained, main)}
		<section class="ui-budget" aria-labelledby="{id}-rest">
			<div class="ui-total">
				<h3 id="{id}-rest" class="ui-section__title">Not explained</h3>
				<strong class="ui-total__figure">{formatGain(change.not_explained, main)}</strong>
			</div>
			<p>It's in transactions written by hand that don't balance within these days.</p>
		</section>
	{/if}
{/if}

{#if of === null}
	{#key since}
		<ChangedSince day={since} {main} {accounts} />
	{/key}
{/if}

<section class="ui-budget" aria-labelledby="{id}-days">
	<h3 id="{id}-days" class="ui-section__title">Day by day</h3>
	{#if days}
		<DaysTable days={days.slice(0, LISTED)} {since} {until} {of} {main} {assets} {accounts} />
	{:else if 'reason' in data.days}
		<LoadProblem reason={data.days.reason} onretry={reload} />
	{/if}
</section>
