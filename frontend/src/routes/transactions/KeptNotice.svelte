<script lang="ts">
	import { Button, Notice } from '$lib/ui';

	let { disabled = false, onstartover }: { disabled?: boolean; onstartover: () => void } = $props();
</script>

<Notice tone="status">
	<div class="ui-kept">
		<p>This isn't saved yet</p>
		<Button {disabled} onclick={onstartover}>Start over</Button>
	</div>
</Notice>
