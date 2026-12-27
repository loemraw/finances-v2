<script lang="ts">
	import { tick, untrack } from 'svelte';
	import { goto } from '$app/navigation';
	import BooksProblem from '$lib/books/BooksProblem.svelte';
	import { backToLink, reload } from '$lib/moves';
	import { changesAddress } from '$lib/navigation';
	import { LinkButton, LoadProblem, Notice, PageHeader, Reason } from '$lib/ui';
	import Answer from './Answer.svelte';
	import { sayChange } from './data';
	import Pickers from './Pickers.svelte';
	import type { PageProps } from './$types';

	let { data }: PageProps = $props();

	let shown = untrack(() => data);

	/** Back puts the focus on the link that someone left by. */
	export const snapshot = backToLink(findAnswer);

	/** What was chosen, until it's answered. Another choice in the meantime adds to it. */
	let chosen = $state.raw<{ since: string; until: string; of: string | null } | null>(null);
	/** The new figure after something was chosen, for screen readers. */
	let said = $state('');

	/** Go to what was chosen, without moving anything that's in view. */
	function ask(asked: { since?: string; until?: string; of?: string | null }) {
		if (data.state === 'ready') {
			const { today, since, until, of } = { ...data, ...chosen, ...asked };
			chosen = { since, until, of };
			// Without a last day, a link that someone keeps goes on until the day it's opened.
			const address = changesAddress({ since, until: until === today ? null : until, of });
			void goto(address, { keepFocus: true, noScroll: true });
		}
	}

	/** Whoever followed a link gets to the answer. In a picker, they stay there. */
	async function arrive() {
		await tick();
		if (!document.activeElement?.closest('[data-stay]')) {
			findAnswer()?.focus({ preventScroll: true });
		}
	}

	function findAnswer(): HTMLElement | null {
		return (
			document.querySelector<HTMLElement>('[data-answer], [data-retry]') ??
			document.querySelector('h1')
		);
	}

	$effect(() => {
		if (data !== shown) {
			shown = data;
			said = untrack(() => chosen) && data.state === 'ready' ? sayChange(data) : '';
			chosen = null;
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
	<Pickers {...data} {...chosen} onask={ask} />
	<Answer {data} />
{/if}

<p class="ui-announced" role="status">{said}</p>
