<script lang="ts">
	import { untrack } from 'svelte';
	import { goto } from '$app/navigation';
	import BooksProblem from '$lib/books/BooksProblem.svelte';
	import { backToLink, reload } from '$lib/moves';
	import { focusLost, LinkButton, LoadProblem, Notice, PageHeader, Reason } from '$lib/ui';
	import MonthFigure from '../budgets/MonthFigure.svelte';
	import {
		isCurrent,
		periodAddress,
		periodAfter,
		periodAround,
		periodTitle,
		periodWords,
		sayFlow,
		type Period
	} from './data';
	import FlowDiagram from './FlowDiagram.svelte';
	import FlowTable from './FlowTable.svelte';
	import PeriodPicker from './PeriodPicker.svelte';
	import type { PageProps } from './$types';

	let { data }: PageProps = $props();

	let shown = untrack(() => data);

	/** Back puts the focus on the link that someone left by. */
	export const snapshot = backToLink(findTitle);

	/** The new figures after another period was chosen, for screen readers. */
	let said = $state('');

	function findTitle(): HTMLElement | null {
		return (
			document.querySelector<HTMLElement>('[data-period-title], [data-retry]') ??
			document.querySelector('h1')
		);
	}

	function ask(period: Period) {
		void goto(periodAddress(period), { keepFocus: true, noScroll: true });
	}

	// What someone pressed can be gone in another period, such as "This month" itself.
	$effect(() => {
		if (data !== shown) {
			shown = data;
			said = data.state === 'ready' ? sayFlow(data) : '';
			void focusLost(findTitle);
		}
	});
</script>

<PageHeader title="Cash flow" />

<BooksProblem problem={data.problem} />

{#if data.state === 'failed'}
	{#if data.isNoPeriod}
		<Notice tone="error">
			<div class="ui-stack ui-stack--sm">
				<Reason reason={data.reason} />
				<div><LinkButton href="/cash-flow">This month</LinkButton></div>
			</div>
		</Notice>
	{:else if data.reason !== data.problem}
		<LoadProblem reason={data.reason} onretry={reload} />
	{/if}
{:else if data.state === 'no-main'}
	<div class="ui-section">
		<p>Cash flow is counted in a main asset, such as US dollars. You haven't chosen one yet.</p>
		<div><LinkButton href="/accounts">Choose it on the Accounts page</LinkButton></div>
	</div>
{:else if data.state === 'no-everyday'}
	<div class="ui-section">
		<p>
			Cash flow is the money that goes into and out of your everyday accounts: the checking, savings
			and credit card accounts you live from. You don't have any yet.
		</p>
		<div><LinkButton href="/accounts">Go to Accounts</LinkButton></div>
	</div>
{:else}
	{@const { today, period, flow, main, assets } = data}
	<PeriodPicker {today} {period} onask={ask} />
	<div class="ui-section__header">
		<h2 class="ui-section__title" tabindex="-1" data-period-title>{periodTitle(period)}</h2>
		<nav
			class="ui-views"
			aria-label="Earlier or later"
			data-sveltekit-keepfocus
			data-sveltekit-noscroll
		>
			<a href={periodAddress(periodAfter(period, -1))}>Previous</a>
			<a href={periodAddress(periodAfter(period, 1))}>Next</a>
			{#if period.kind !== 'days' && !isCurrent(period, today)}
				<a href={periodAddress(periodAround(period.kind, today))}>This {period.kind}</a>
			{/if}
		</nav>
	</div>
	<div class="ui-figures">
		<MonthFigure label="Money in" total={flow.in} {main} {assets} />
		<MonthFigure label="Money out" total={flow.out} {main} {assets} />
		<MonthFigure label="Left over" total={flow.left} {main} {assets} />
	</div>
	{#if flow.nodes.length > 0}
		<div class="ui-flow">
			<FlowDiagram {flow} {main} label="Cash flow {periodWords(period)}" />
			<FlowTable {flow} {main} />
		</div>
	{:else if flow.in.missing.length === 0 && flow.out.missing.length === 0}
		<p>No money came in or went out {periodWords(period)}.</p>
	{/if}
{/if}

<p class="ui-announced" role="status">{said}</p>
