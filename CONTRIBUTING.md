# Contributing

Contributions that fix bugs, address issues or add useful functionality are welcome. Every contribution is held to the standards below, whatever its size, or however it was produced.

## Before you start

Pull requests from contributors outside the maintainers must reference an issue that a maintainer has acknowledged. Please open an issue describing the problem and what you intend to do, and wait for feedback before investing significant effort.

A pull request must stay within the scope agreed in its issue. Anything beyond that requires its own discussion.

## Expectations

Changes must:

 - Address the agreed problem and nothing else
 - Follow existing design and conventions
 - Be as simple and small as the problem allows
 - Be tested in proportion to the change

In particular:

 - Use what already exists, e.g. prefer stock systemd or existing tooling rather than custom code. Please only write custom code for what they can't do.
 - New metadata or configuration goes through the existing layer engine, not a separate parser.
 - Don't duplicate checks that other tools already make. An image builder is responsible for the configuration they choose, so don't parse options passed to genimage, mkfs, cryptsetup and other tools, or add guards for errors they already report.
 - IDP and PMAP schemas must remain abstract and be usable without rpi-image-gen, so descriptions mustn't refer to `IGconf_*` variables or to a particular tool.
 - Tests should use the existing harnesses.
 - The documentation states facts. Please edit the source - generated HTML should not be part of a pull request.

## AI-assisted contributions

AI tools may be used, but their output is held to the same standards as any other contribution. Maintainers are interested in contributions that demonstrate considered engineering decisions, not simply working output. AI-generated explanations, documentation or test results are not, in themselves, evidence that a contributor understands or has verified their implementation. Maintainers may request changes, additional evidence or further demonstrations of understanding before reviewing or accepting a contribution.

You are responsible for every line you submit, and you must understand it, have verified it and be able to explain it.

Maintainer time is limited, and we won't spend it reviewing code changes the author hasn't. If a pull request looks like AI output submitted without careful review, it will likely be closed - usually without a detailed comment. Typical signs of this are:

 - Changes beyond the agreed scope
 - Checks for situations that haven't been raised
 - Code or tests out of proportion to the problem
 - Descriptions or comments that restate the code rather than explain it
 - Plausible sounding mechanics that turn out to be invented, e.g. options, behaviour or interfaces that don't exist

If you think we've closed yours by mistake, please reply on the pull request explaining the change in your own words, and we'll take another look.

## Pull requests

The description should cover the issue being addressed, what the change does and why, and how it was tested, including on hardware where that applies.

You must be able to answer review questions about your change yourself. Answers relayed from a tool, or that don't engage with the question, are grounds for closing the pull request. Pull requests that don't follow these guidelines may be closed without review.

Opening a pull request does not mean it will be accepted, or that maintainers will do the work needed to make it acceptable.

Contributions are made under the project's licence (see `LICENSE`).

Thank you for contributing.
