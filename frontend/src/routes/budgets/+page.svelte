<script lang="ts">
	import { tick, untrack } from 'svelte';
	import BooksProblem from '$lib/books/BooksProblem.svelte';
	import { formatMonth } from '$lib/format';
	import { backToLink, reload } from '$lib/moves';
	import { focusLost, LinkButton, LoadProblem, Notice, PageHeader, Reason } from '$lib/ui';
	import BudgetMonth from './BudgetMonth.svelte';
	import { monthAddress, monthAfter } from './data';
	import type { PageProps } from './$types';

	let { data }: PageProps = $props();

	let shown = untrack(() => data);

	/** Back puts the focus on the link that someone left by. */
	let outsideOpen = $state(false);
	const links = backToLink(findTitle);
	const capture = () => ({ link: links.capture(), outsideOpen });
	export const snapshot = {
		capture,
		async restore(saved: ReturnType<typeof capture>) {
			outsideOpen = saved.outsideOpen;
			await tick();
			links.restore(saved.link);
		}
	};

	function findTitle(): HTMLElement | null {
		return (
			document.querySelector<HTMLElement>('[data-month]') ??
			document.querySelector<HTMLElement>('[data-retry]') ??
			document.querySelector('h1')
		);
	}

	// What someone pressed can be gone in another month, such as "This month" itself.
	$effect(() => {
		if (data !== shown) {
			shown = data;
			outsideOpen = false;
			void focusLost(findTitle);
		}
	});
</script>

<PageHeader title="Budgets" />

<BooksProblem problem={data.problem} />

{#if data.state === 'failed'}
	{#if data.isNoMonth}
		<Notice tone="error">
			<div class="ui-stack ui-stack--sm">
				<Reason reason={data.reason} />
				<div><LinkButton href="/budgets">This month</LinkButton></div>
			</div>
		</Notice>
	{:else if data.reason !== data.problem}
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
			{#if month !== data.budget.spending.today.slice(0, 7)}
				<a href="/budgets">This month</a>
			{/if}
		</nav>
	</div>
	{#key data}
		<BudgetMonth initial={data} bind:outsideOpen />
	{/key}
{/if}
