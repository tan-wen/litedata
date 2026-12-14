package com.litedata.metric;

import java.util.function.Supplier;

public final class MetricFieldException extends IllegalArgumentException {
    private final String field;

    public MetricFieldException(String field, String message) {
        super(message);
        this.field = field;
    }

    private MetricFieldException(String field, IllegalArgumentException cause) {
        super(cause.getMessage(), cause);
        this.field = field;
    }

    public String field() {
        return field;
    }

    static <T> T atField(String field, Supplier<T> validation) {
        try {
            return validation.get();
        } catch (IllegalArgumentException e) {
            throw new MetricFieldException(field, e);
        }
    }
}
