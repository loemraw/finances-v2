<script lang="ts">
	import BooksProblem from '$lib/books/BooksProblem.svelte';
	import { formatMonth } from '$lib/format';
	import { reload } from '$lib/moves';
	import { LinkButton, LoadProblem, PageHeader } from '$lib/ui';
	import BudgetMonth from './BudgetMonth.svelte';
	import { monthAddress, monthAfter, thisMonth } from './data';
	import type { PageProps } from './$types';

	let { data }: PageProps = $props();
</script>

<PageHeader title="Budgets" />

<BooksProblem problem={data.problem} />

{#if data.state === 'failed'}
	{#if data.reason !== data.problem}
		<LoadProblem reason={data.reason} onretry={reload} />
	{/if}
{:else if data.state === 'no-main'}
	<div class="ui-section">
		<p>A budget needs a main asset, such as US dollars, to count everything in.</p>
		<div><LinkButton href="/accounts">Choose it on the Accounts page</LinkButton></div>
	</div>
{:else if data.state === 'no-everyday'}
	<div class="ui-section">
		<p>
			A budget counts the money that goes into and out of your everyday accounts: the checking,
			savings and credit card accounts you live from. You don't have any yet.
		</p>
		<div><LinkButton href="/accounts">Go to Accounts</LinkButton></div>
	</div>
{:else}
	{@const { month } = data.budget}
	<div class="ui-section__header">
		<h2 class="ui-section__title" tabindex="-1" data-month>{formatMonth(month)}</h2>
		<nav class="ui-views" aria-label="Month" data-sveltekit-keepfocus data-sveltekit-noscroll>
			<a href={monthAddress(monthAfter(month, -1))}>Previous month</a>
			<a href={monthAddress(monthAfter(month, 1))}>Next month</a>
			{#if month !== thisMonth()}
				<a href="/budgets">This month</a>
			{/if}
		</nav>
	</div>
	{#key data}
		<BudgetMonth initial={data} />
	{/key}
{/if}
