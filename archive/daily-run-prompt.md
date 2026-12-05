Use $audre-operate to run a collection across the facebook and reddit profiles, using this strategy:

* Retrive a list of all individual targets in the facebook profile, and the reddit profile
* Build two task lists, each task list for all targets in a profile. Each item in the task list should be an instruction to execute `audre run` with a filter for just a single target from the available plan targets in that profile -- these individual target runs within a task list MUST be run sequentially, never starting a new targeted run before the previous targeted run has either succeeded or failed. The two task lists can be run in parallel (one task list sequentially running targets from the reddit profile, the other task list sequentially running targets from the facebook profile)
* If a run fails due to a transient error (e.g. temporary network issue, etc.), delay 10 minutes, then try that run again
* If a run fails due to a client error (software issue with audre, like a broken parser, etc.), attempt to use $audre-repair to fix the issue, then try that run again. If you are unable to fix a failure after three tries, stop the execution of that task list and inform the developer here
* After a successful run of an individual target, begin the next run in that task list

You are in the correct Python environment, and audre is correctly installed, with config in the default location, so no --config arg should be
necessary.

Use the update_plan tool to create this exact master task list for the goal -- you may perform other tracking of progress as necessary to complete the goal

* Create goal-specific target lists and validate both profiles
* Run Facebook and Reddit queues in parallel; run targets sequentially within each queue and handle failures as requested
* Verify all Facebook and Reddit target outcomes and published records

When you give progress updates on the goal, make sure to include which target number is active for each plan, and a completed/total stat for each plan.
