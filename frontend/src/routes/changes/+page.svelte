<script lang="ts">
	import { tick, untrack } from 'svelte';
	import { goto } from '$app/navigation';
	import BooksProblem from '$lib/books/BooksProblem.svelte';
	import { backToLink, reload } from '$lib/moves';
	import { changesAddress } from '$lib/navigation';
	import { LinkButton, LoadProblem, Notice, PageHeader, Reason } from '$lib/ui';
	import Answer from './Answer.svelte';
	import { sayChange, stepOf, type Dates, type Selection } from './data';
	import Pickers from './Pickers.svelte';
	import type { PageProps } from './$types';

	let { data }: PageProps = $props();

	let shown = untrack(() => data);

	/** Back puts the focus on the link that someone left by. */
	export const snapshot = backToLink(findAnswer);

	/** What was chosen, until it's answered. Another choice in the meantime adds to it. */
	let chosen = $state.raw<Selection | null>(null);
	/** Chart browsing belongs to the open page. */
	let chartWindow = $state.raw<Dates | null>(null);
	let said = $state('');

	function ask(asked: Partial<Selection>, plotted?: Dates) {
		if (data.state !== 'ready') {
			return;
		}
		const previous = chosen ?? data;
		const { since, until, of, period } = { ...previous, ...asked };
		if (plotted) {
			chartWindow = plotted;
		} else if (since !== previous.since || until !== previous.until || period !== previous.period) {
			chartWindow = null;
		}
		chosen = { since, until, of, period };
		const address = changesAddress({
			since,
			until: plotted || until !== data.today ? until : null,
			of,
			period: period === stepOf(since, until) ? null : period
		});
		void goto(address, { keepFocus: true, noScroll: true });
	}

	/** Whoever followed a link gets to the answer. In a picker or chart they stay there. */
	async function arrive() {
		await tick();
		if (!document.activeElement?.closest('[data-stay]')) {
			findAnswer()?.focus({ preventScroll: true });
		}
	}

	function findAnswer(): HTMLElement | null {
		return document.querySelector('[data-answer], [data-retry]') ?? document.querySelector('h1');
	}

	$effect(() => {
		if (data !== shown) {
			shown = data;
			const wasChosen = untrack(() => chosen);
			if (!wasChosen) {
				chartWindow = null;
			}
			said = wasChosen && data.state === 'ready' ? sayChange(data) : '';
			chosen = null;
			void arrive();
		}
	});
</script>

<PageHeader title="What changed" class="ui-changes-header" />

<BooksProblem problem={data.problem} />

{#if data.state === 'failed'}
	{#if data.isNothing}
		<Notice tone="error">
			<div class="ui-stack ui-stack--sm">
				<Reason reason={data.reason} />
				<div><LinkButton href="/changes">The last 30 days</LinkButton></div>
			</div>
		</Notice>
	{:else if data.reason !== data.problem}
		<LoadProblem reason={data.reason} onretry={reload} />
	{/if}
{:else if data.state === 'no-main'}
	<div class="ui-section">
		<p>What changed is counted in a main asset, such as US dollars. You haven't chosen one yet.</p>
		<div><LinkButton href="/accounts">Choose it on the Accounts page</LinkButton></div>
	</div>
{:else}
	<Pickers {...data} {...chosen} onask={ask} />
	<Answer {data} {chartWindow} onview={(dates) => (chartWindow = dates)} onselect={ask} />
{/if}

<p class="ui-announced" role="status">{said}</p>
