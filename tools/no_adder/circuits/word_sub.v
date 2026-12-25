// Pre-mapping check: a word subtract whose result is discarded.
module word_sub (input wire [7:0] a, input wire [7:0] b, output wire borrow);
    wire [7:0] unused;
    assign {borrow, unused} = {1'b0, a} - {1'b0, b};
endmodule
