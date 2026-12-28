<script lang="ts">
	import { formatGain, formatMoney, formatRecentDate, isVisible } from '$lib/format';
	import { LoadProblem } from '$lib/ui';
	import MissingPrices from '../budgets/MissingPrices.svelte';
	import { placeName } from '../budgets/data';
	import ChangedAfterwards from './ChangedAfterwards.svelte';
	import MoneyTable from './MoneyTable.svelte';
	import PricesTable from './PricesTable.svelte';
	import WorthLine from './WorthLine.svelte';
	import {
		AFTERWARDS,
		loadChange,
		periodWords,
		signOf,
		splitWords,
		type Change,
		type ChangesData,
		type Dates,
		type Later,
		type Part,
		type Selection
	} from './data';

	interface Props {
		data: ChangesData;
		chartWindow: Dates | null;
		onview: (dates: Dates) => void;
		onselect: (asked: Partial<Selection>, plotted: Dates) => void;
	}

	let { data, chartWindow, onview, onselect }: Props = $props();

	const id = $props.id();
	const { today, since, until, of, main, assets, accounts } = $derived(data);
	const view = $derived(chartWindow ?? { since, until });
	let retried = $state.raw<{ source: ChangesData; change: Part<Change> } | null>(null);
	const report = $derived(retried?.source === data ? retried.change : data.change);
	const change = $derived('value' in report ? report.value : null);
	/** What got its first price is in the change, and the table of prices says so. */
	const unpriced = $derived.by(() => {
		const priced = change?.prices.reasons.filter((r) => r.is_first).map((r) => r.asset) ?? [];
		return change?.change.missing.filter((asset) => !priced.includes(asset)) ?? [];
	});
	const split = $derived(change && splitWords(change.money));
	/** What the books said about the first day back then, if that's something else. */
	let later = $state.raw<Later | null>(null);
	let compact = $state(false);
	const name = $derived(of === null ? 'Net worth' : placeName(of, accounts));
	const money = (amount: string | null) =>
		amount === null ? 'No price' : formatMoney(amount, main);

	async function retryReport() {
		const source = data;
		const change = await loadChange(source);
		if (source === data) {
			retried = { source, change };
		}
	}
</script>

{#snippet signed(amount: string, className: string)}
	<span class={className} data-sign={signOf(amount)}>{formatGain(amount, main)}</span>
{/snippet}

{#if change}
	<div class="ui-answer">
		<h2 class="ui-answer__change" tabindex="-1" data-answer>
			<strong class="ui-answer__figure">
				{change.change.value === null ? 'No price' : formatGain(change.change.value, main)}
			</strong>
			<span>{periodWords(since, until)}</span>
		</h2>
		{#if change.change.value !== null}
			<p class="ui-answer__sources">
				<span>Prices {@render signed(change.prices.total, 'ui-amount')}</span>
				<span>Money {@render signed(change.money.total, 'ui-amount')}</span>
			</p>
		{/if}
		<div class="ui-answer__books">
			<p class="ui-answer__ends">
				<span
					><span class="ui-amount">{money(change.start.value)}</span> on {formatRecentDate(
						since
					)}</span
				>
				<span aria-hidden="true">→</span>
				<span
					><span class="ui-amount">{money(change.end.value)}</span> on {formatRecentDate(
						until
					)}</span
				>
			</p>
			{#if of === null && later}
				<p>
					<a href="#{AFTERWARDS}"
						>The books said {formatMoney(later.said, main)} for {formatRecentDate(since)} at the time</a
					>
				</p>
			{/if}
		</div>
		{#if unpriced.length > 0}
			<p class="ui-answer__note"><MissingPrices missing={unpriced} {assets} /></p>
		{/if}
	</div>
{:else if 'reason' in report}
	<div class="ui-answer">
		<LoadProblem
			reason={report.reason}
			onretry={retryReport}
			findLoaded={() => document.querySelector<HTMLElement>('[data-answer]')}
		/>
	</div>
{/if}

<WorthLine {name} {main} {since} {until} {of} {today} {view} {onview} {onselect} />

{#if change}
	<PricesTable
		reasons={change.prices.reasons}
		total={change.prices.total}
		{main}
		{assets}
		bind:compact
	/>

	<section class="ui-budget ui-changes-section" aria-labelledby="{id}-money">
		<div class="ui-total">
			<h3 id="{id}-money" class="ui-section__title">Money</h3>
			{@render signed(change.money.total, 'ui-total__figure')}
		</div>
		{#if split}
			<p>{split}</p>
		{/if}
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

	{#if change.not_explained !== null && isVisible(change.not_explained, main)}
		<section class="ui-budget ui-changes-section" aria-labelledby="{id}-rest">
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
		<ChangedAfterwards day={since} {main} {accounts} bind:later />
	{/key}
{/if}
