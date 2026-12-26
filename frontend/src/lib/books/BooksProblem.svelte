<script lang="ts">
	import { reload } from '$lib/moves';
	import { Button, Notice, Reason } from '$lib/ui';

	/** What hledger says is wrong, or null if nothing is. */
	let { problem }: { problem: string | null } = $props();

	const EXPLANATION =
		'The books were changed outside the app, and hledger finds a problem in them. ' +
		"Nothing can be saved until it's fixed.";
</script>

{#if problem !== null}
	<div class="ui-section">
		<Notice tone="error">
			<div class="ui-stack ui-stack--sm">
				<p>{EXPLANATION}</p>
				<Reason reason={problem} />
				<div><Button onclick={reload}>Check again</Button></div>
			</div>
		</Notice>
	</div>
{/if}
