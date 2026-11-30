Use $audre-operate to run a collection across all plans in the default profile, using this strategy:

* Retrive a list of all individual targets in both plans
* Build a task list, each item in the task list should be an instruction to execute `audre run` with a filter for just a single target from the available profile targets -- these individual target runs MUST be run sequentially, never starting a new targeted run before the previous targeted run has either succeeded or failed
* If a run fails due to a transient error (e.g. temporary network issue, etc.), delay 10 minutes, then try that run again
* If a run fails due to a client error (software issue with audre, like a broken parser, etc.), attempt to use $audre-repair to fix the issue, then try that run again. If you are unable to fix a failure after three tries, stop the execution of the task list and inform the developer here
* After a successful run of an individual target, pause 10 minutes as a 'cool off' period, then begin the next run

You are in the correct Python environment, and audre is correctly installed, with config in the default location, so no --config arg should be
necessary.
