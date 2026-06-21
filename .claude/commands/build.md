Build and run a loop-builder pipeline for the given topic.

Topic: $ARGUMENTS

Do the following:
1. From /Users/jonathanbrasfield/repo/loop-builder, run `python3 build_loop.py "<topic>"` with the topic the user provided. Show output as it runs.
2. Get the slug: `python3 -c "import memory,sys; print(memory.slugify(sys.argv[1]))" "<topic>"`
3. Create an output folder at ~/Desktop/loop-output if it doesn't exist.
4. Run `python3 run_loop.py "output/<slug>" --workdir ~/Desktop/loop-output --allow-write --allow-web`
5. When the run finishes, show: verified/blocked status, budget used, and the path to the output file.
6. If a report was written, display its contents.
