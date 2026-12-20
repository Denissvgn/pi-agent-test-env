kind: added
A workflow builds the core image on a native AMD64 runner and runs `preflight` and `smoke` there with the real Pi against a scripted model, every week and on changes to the image or the runtime. The core image on native AMD64 is now verified in CI with a scripted model; native AMD64 stays unqualified.
