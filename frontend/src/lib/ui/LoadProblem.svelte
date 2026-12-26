<script lang="ts">
	import Button from './Button.svelte';
	import { focusLost } from './focus';
	import Notice from './Notice.svelte';
	import Reason from './Reason.svelte';

	interface Props {
		reason: string;
		disabled?: boolean;
		onretry: () => Promise<void>;
		/** Where the focus goes when it has loaded: the title of the page, if this stands for all of it. */
		findLoaded?: () => HTMLElement | null | undefined;
	}

	let {
		reason,
		disabled = false,
		onretry,
		findLoaded = () => document.querySelector('h1')
	}: Props = $props();

	let attempts = $state(0);
	let trying = $state(false);
	let element: HTMLElement | undefined = $state();

	async function retry() {
		trying = true;
		await onretry();
		trying = false;
		attempts += 1;
		// The button is a new one, or gone with the problem.
		await focusLost(() => element?.querySelector('button') ?? findLoaded());
	}
</script>

<!-- Replaced after each attempt, so that a screen reader announces a problem that remains. -->
{#key attempts}
	<Notice tone="error">
		<div class="ui-stack ui-stack--sm" bind:this={element}>
			<Reason {reason} />
			<div><Button data-retry disabled={disabled || trying} onclick={retry}>Try again</Button></div>
		</div>
	</Notice>
{/key}
