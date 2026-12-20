kind: added
A workflow builds the core image on a native AMD64 runner and runs `preflight` and `smoke` there with the real Pi against a scripted model, every week and on changes to the image or the runtime. It exercises the platform, not a model, and is not a qualification.
