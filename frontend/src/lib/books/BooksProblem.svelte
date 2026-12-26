<script lang="ts">
	import { reload } from '$lib/moves';
	import { Button, Notice } from '$lib/ui';

	interface Props {
		/** What hledger says is wrong, or null if nothing is. */
		problem: string | null;
		oncheck?: () => Promise<void>;
	}

	let { problem, oncheck = reload }: Props = $props();

	const EXPLANATION =
		'The books were changed outside the app, and hledger finds a problem in them. ' +
		"Nothing can be saved until it's fixed.";
</script>

{#if problem !== null}
	<div class="ui-section">
		<Notice tone="error">
			<div class="ui-stack ui-stack--sm">
				<p>{EXPLANATION}</p>
				<pre class="ui-code">{problem}</pre>
				<div><Button onclick={oncheck}>Check again</Button></div>
			</div>
		</Notice>
	</div>
{/if}
