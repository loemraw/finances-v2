<script lang="ts">
	import { Button, Notice } from '$lib/ui';

	let { reason, onretry }: { reason: string; onretry: () => void } = $props();
</script>

<Notice tone="error">
	<div class="ui-stack ui-stack--sm">
		<p>{reason}</p>
		<div><Button onclick={onretry}>Try again</Button></div>
	</div>
</Notice>
