<script lang="ts">
	import { tick, untrack } from 'svelte';
	import { goto } from '$app/navigation';
	import BooksProblem from '$lib/books/BooksProblem.svelte';
	import { today } from '$lib/input';
	import { reload } from '$lib/moves';
	import { changesAddress } from '$lib/navigation';
	import { LinkButton, LoadProblem, Notice, PageHeader, Reason } from '$lib/ui';
	import Answer from './Answer.svelte';
	import Pickers from './Pickers.svelte';
	import type { PageProps } from './$types';

	let { data }: PageProps = $props();

	let shown = untrack(() => data);

	/** Go to what was chosen, without moving anything that's in view. */
	function ask(asked: { since?: string; until?: string; of?: string | null }) {
		if (data.state === 'ready') {
			const { since, until, of } = { ...data, ...asked };
			// Without a last day, a link that someone keeps goes on until the day it's opened.
			const address = changesAddress({ since, until: until === today() ? null : until, of });
			void goto(address, { keepFocus: true, noScroll: true });
		}
	}

	/** Whoever followed a link gets to the answer. In a picker or the line, they stay there. */
	async function arrive() {
		await tick();
		if (!document.activeElement?.closest('[data-stay]')) {
			const answer = document.querySelector<HTMLElement>('[data-answer], [data-retry], h1');
			answer?.focus({ preventScroll: true });
		}
	}

	$effect(() => {
		if (data !== shown) {
			shown = data;
			void arrive();
		}
	});
</script>

<PageHeader title="What changed" />

<BooksProblem problem={data.problem} />

{#if data.state === 'failed'}
	{#if data.isNothing}
		<Notice tone="error">
			<div class="ui-stack ui-stack--sm">
				<Reason reason={data.reason} />
				<div><LinkButton href="/changes">The last two days</LinkButton></div>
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
	<Pickers {...data} onask={ask} />
	<Answer {data} onask={ask} />
{/if}
