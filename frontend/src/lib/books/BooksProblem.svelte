<script lang="ts">
	import { reload } from '$lib/moves';
	import { Button, Notice } from '$lib/ui';

	/** What hledger says is wrong, or null if nothing is. */
	let { problem }: { problem: string | null } = $props();
</script>

{#if problem !== null}
	<div class="ui-section">
		<Notice tone="error">
			<div class="ui-stack ui-stack--sm">
				<p>
					The books were changed outside the app, and hledger finds a problem in them. Nothing can
					be saved until it's fixed.
				</p>
				<pre class="ui-code">{problem}</pre>
				<div><Button onclick={reload}>Check again</Button></div>
			</div>
		</Notice>
	</div>
{/if}
