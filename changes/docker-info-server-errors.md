kind: fixed
A `docker info` answer whose `ServerErrors` hold a lone surrogate escape (such as `\ud800`) is refused as an unusable Docker daemon with the coded reason `docker-error`, and the escape stays visible in the message. Before, the run stopped with an internal encoding error instead.
