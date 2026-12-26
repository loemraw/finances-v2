<script lang="ts">
	import { searchAddress } from '$lib/navigation';
	import { Button, Notice, Words } from '$lib/ui';
	import type { Outcome } from './shown';

	interface Props {
		/** What was saved last. */
		done: Outcome | null;
		/** What was saved before a load failed, so the page still shows the books from before it. */
		stale: Outcome | null;
		disabled?: boolean;
		onretry: () => void;
		/** Where the focus goes when what had it is gone. */
		element: HTMLElement | undefined;
	}

	let { done, stale, disabled = false, onretry, element = $bindable() }: Props = $props();
</script>

<!-- At the bottom of the window, so that it's seen anywhere on the page and moves nothing. -->
<div class="ui-said" role="status" tabindex="-1" data-result bind:this={element}>
	{#if stale}
		<Notice tone="status" announced>
			<div class="ui-stack ui-stack--sm">
				<p>
					{#if stale.text}<Words text={stale.text} />. But the{:else}The{/if} page couldn't refresh. What's
					shown is from before.
				</p>
				<div><Button {disabled} onclick={onretry}>Try again</Button></div>
			</div>
		</Notice>
	{:else if done}
		<Notice tone="status" announced>
			<Words text={done.text} />{#if done.canUndo}. You can undo it on the <a href="/history"
					>History</a
				> page.{/if}
			{#if done.search}<a class="ui-inline-link" href={searchAddress(done.search)}>Show it</a>{/if}
		</Notice>
	{/if}
</div>
