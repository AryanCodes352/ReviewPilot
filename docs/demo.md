# Sandbox demo

[Open the demo pull request](https://github.com/AryanCodes352/reviewpilot-sandbox/pull/1). The synthetic change makes `cart_total([])` return `None`. A caller uses the total in arithmetic and would raise `TypeError` on an empty cart.

1. Open the App’s inline review to see the changed line and the one-click `return 0` suggestion. [Inline review](https://github.com/AryanCodes352/reviewpilot-sandbox/pull/1#discussion_r5053644029)
2. Open the App’s PR-level summary to see the review outcome and scope. The `review` command updates the same summary. [Sticky summary](https://github.com/AryanCodes352/reviewpilot-sandbox/pull/1#issuecomment-8060499483)
3. Read the App’s thread replies for the explanation and proposed correction. [Explain](https://github.com/AryanCodes352/reviewpilot-sandbox/pull/1#discussion_r5053675124) · [Fix](https://github.com/AryanCodes352/reviewpilot-sandbox/pull/1#discussion_r5053676040)

The posted review used a scripted provider. Real GitHub webhook redeliveries were verified separately and produced one durable job. [Evaluation report](evaluation.md)
