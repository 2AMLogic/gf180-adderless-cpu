`timescale 1ns/1ps

// DR-0003 transition monitor on the hold-repaired, SDF-annotated core.
// Settle the first ROM byte at t = 75 ns of the fetch cycle. Exercise both
// ROM round-trip limits after each fetch: an invalid byte at +1 ns and
// the next byte settled at +75 ns.
module tb_select_timing;
    localparam [7:0] NOP = 8'he3;
    reg clk = 0;
    reg rst_n = 1;
    reg [7:0] opcode = NOP;
    wire [7:0] pins;

    adderless_core dut (
        .clk(clk), .rst_n(rst_n), .prog_data(opcode), .select(pins),
        .data_i(8'h34), .irq(1'b0)
    );

    always #50 clk = ~clk;

    reg watching = 0;
    reg stable = 0;
    reg [7:0] expected;
    reg [7:0] next_select;
    integer cases = 0;
    integer windows = 0;
    integer violations = 0;
    reg [1023:0] sdf;

    task check_pins;
        if (watching &&
            (stable ? pins !== expected :
             pins !== 8'h00 && pins !== expected && pins !== next_select)) begin
            violations = violations + 1;
            if (violations <= 8)
                $display("select mismatch: case=%0d time=%0.3f ns vector=%02h expected=%02h next=%02h stable=%b",
                         cases, $realtime, pins, expected, next_select, stable);
        end
    endtask

    always @(pins) check_pins;

    task begin_case(input [2:0] first);
        begin
            watching = 0;
            @(negedge clk);
            rst_n = 0;
            opcode = NOP;
            repeat (2) @(negedge clk);
            rst_n = 1;
            cases = cases + 1;
            #25 opcode = {5'b11011, first};
        end
    endtask

    task check_read(input [2:0] port, input [7:0] following);
        begin
            // Entry is 37.5 ns after the falling edge of the fetch cycle.
            expected = 8'h01 << port;
            next_select = following[7:3] == 5'b11011
                          ? 8'h01 << following[2:0] : 8'h00;
            stable = 1;
            watching = 1;
            windows = windows + 1;
            check_pins;
            @(posedge clk);
            #1 opcode = ~opcode;
            #74 opcode = following;
            @(posedge clk);
            #1 check_pins;
            #0.001;
            // Keep checking the identical vector between same-port reads.
            if (expected != next_select) stable = 0;
        end
    endtask

    task check_idle;
        begin
            @(negedge clk);
            #37.5;
            expected = 8'h00;
            stable = 1;
            check_pins;
            watching = 0;
        end
    endtask

    integer first, second;
    initial begin
        if (!$value$plusargs("sdf=%s", sdf)) $fatal(1, "missing +sdf");
        $sdf_annotate(sdf, dut);
        for (first = 0; first < 8; first = first + 1) begin
            begin_case(first[2:0]);
            #12.5 check_read(first[2:0], NOP);
            check_idle;
            for (second = 0; second < 8; second = second + 1) begin
                begin_case(first[2:0]);
                #12.5 check_read(first[2:0], {5'b11011, second[2:0]});
                @(negedge clk);
                #37.5 check_read(second[2:0], NOP);
                check_idle;
            end
        end
        $display("SELECT_TIMING_RESULT cases=%0d windows=%0d violations=%0d",
                 cases, windows, violations);
        $finish;
    end
endmodule
